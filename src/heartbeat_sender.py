# src/heartbeat_sender.py
import threading
import time
import requests
import socket
import netifaces
import subprocess
import os

from mds_logging import get_logger
from src.params import Params
from src.drone_config import DroneConfig
from src.gcs_auth_client import gcs_auth_headers, gcs_api_url, preserve_machine_auth
from src.network_status import build_network_info
from src.enrollment_endpoints import EndpointIdentity, EndpointReport, InterfaceAddress
from src.settings.identity import load_node_identity, resolve_hw_id
from src.settings.runtime import resolve_runtime_mode
from src.project_data.native_context import SelectedNativeContext
from src.pixeagle_pairing_node import CameraPairingNode
from src.swarm_runtime_state import get_runtime_assignment_path, read_runtime_swarm_assignment

logger = get_logger("heartbeat")
swarm_link_logger = get_logger("smart_swarm.link")


def formation_readback(hw_id, assignment):
    """Report active local controller evidence without inferring file delivery."""
    if assignment:
        same_receiver = str(assignment.get('hw_id')) == str(hw_id) and bool(assignment.get('session_id'))
        return {'formation_observed': same_receiver,
                'active_formation': ({key: assignment.get(key) for key in ('follow', 'applied_revision')}
                                     if same_receiver else None)}
    latest = read_runtime_swarm_assignment()
    idle = (not get_runtime_assignment_path().exists() or
            bool(latest and str(latest.get('hw_id')) == str(hw_id) and latest.get('active') is False))
    return {'formation_observed': idle, 'active_formation': None}

class HeartbeatSender:
    """
    Periodically sends a POST request (heartbeat) to GCS with
    timestamp, hw_id, pos_id,detected_pos_id, and discovered Netbird IP.
    """
    # Class-level flags to prevent log spam for expected SITL failures
    _network_info_error_logged = False
    _netbird_error_logged = False
    _gcs_connection_error_logged = False
    _gcs_connected = False
    _gcs_rejection_reason = None

    def __init__(self, drone_config: DroneConfig | None = None, *, identity: dict | None = None):
        if (drone_config is None) == (identity is None):
            raise ValueError("Provide either running configuration or unassigned installed identity")
        self._presence_identity = None
        if identity is not None:
            validated = EndpointIdentity.model_validate({
                "node_uuid": identity.get("node_uuid"), "hw_id": str(identity.get("hw_id")),
                "runtime_mode": identity.get("runtime_mode")})
            if validated.runtime_mode != Params.runtime_mode:
                raise ValueError("Presence identity differs from the running mode")
            self._presence_identity = (validated.node_uuid, validated.hw_id, validated.runtime_mode)
        self.drone_config = drone_config
        self._configuration_lock = threading.Lock()
        self._native_lifecycle = None
        self.interval = Params.heartbeat_interval
        self.gcs_ip = Params.GCS_IP  # Use centralized GCS IP from Params
        self.gcs_port = Params.gcs_api_port
        self.running = False
        self._stopped = False
        self._stop_event = threading.Event()
        self._camera_pairing = CameraPairingNode(self._stop_event)
        self.thread = None

    def set_native_lifecycle(self, status):
        """Publish the owner's bounded snapshot without querying it from this thread."""
        with self._configuration_lock:
            self._native_lifecycle = dict(status)

    def install_configuration(self, config, *, lifecycle=None):
        """One startup handover, preserving the sender's installed identity."""
        context = getattr(config, "native_context", None)
        if self._presence_identity is None or not isinstance(context, SelectedNativeContext):
            raise ValueError("Managed presence requires selected native inputs")
        if (context._projection.device_uuid, str(config.hw_id), context.mode) != self._presence_identity:
            raise ValueError("Configuration does not belong to this presence owner")
        if context.hw_id != config.hw_id:
            raise ValueError("A peer observation cannot own local presence")
        with self._configuration_lock:
            if self.drone_config is not None and self.drone_config is not config:
                raise ValueError("Presence is already bound to running configuration")
            self.drone_config = config
            if lifecycle is not None:
                self._native_lifecycle = dict(lifecycle)

    def start(self):
        """
        Start the heartbeat thread.
        """
        if not self.gcs_ip and not os.environ.get("MDS_GCS_API_BASE_URL"):
            logger.warning("GCS IP not configured in Params. Heartbeat will not start.")
            return

        if self.running:
            logger.warning("HeartbeatSender is already running.")
            return
        if (self.thread and self.thread.is_alive()) or not self._camera_pairing.settled():
            raise RuntimeError("The previous heartbeat worker is still stopping")

        self.running = True
        self._stopped = False
        self._stop_event.clear()
        self.thread = threading.Thread(target=self._heartbeat_loop, daemon=True)
        self.thread.start()
        logger.info("HeartbeatSender started.")

    def clear_configuration(self, config, *, lifecycle=None):
        """Withdraw one native binding while retaining installed-identity presence."""
        with self._configuration_lock:
            if self._presence_identity is None:
                raise ValueError("Only managed presence can withdraw a configuration")
            if self.drone_config is not None and self.drone_config is not config:
                raise ValueError("Presence is bound to another native configuration")
            self.drone_config = None
            if lifecycle is not None:
                self._native_lifecycle = dict(lifecycle)

    def stop(self, *, wait=False):
        """Request stop; managed owners wait for the worker before releasing storage."""
        self.running = False
        self._stopped = True
        self._stop_event.set()
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=None if wait else 2)
        camera_settled = self._camera_pairing.settled(wait=wait)
        stopped = not (self.thread and self.thread.is_alive()) and camera_settled
        logger.info("HeartbeatSender %s.", "stopped" if stopped else "stopping")
        return stopped

    def _heartbeat_loop(self):
        """
        Main loop that sends heartbeats every `self.interval` seconds.
        """
        while self.running:
            try:
                self.send_heartbeat()
            except Exception as e:
                logger.error(f"HeartbeatSender encountered an error: {e}", exc_info=True)
            self._stop_event.wait(self.interval)

    def send_heartbeat(self):
        """
        Sends a single HTTP POST request with minimal data:
        - hw_id
        - pos_id
        - detected_pos_id
        - current Netbird IP (or fallback to CSV ip)
        - timestamp
        """
        # API payloads use string IDs for backward compatibility across mixed
        # drone/GCS versions, even though local config stores hw_id as int.
        with self._configuration_lock:
            config = self.drone_config
            native_lifecycle = self._native_lifecycle
        if self._presence_identity is not None:
            node_uuid, hw_id, runtime_mode = self._presence_identity
            installed = load_node_identity() or {}
            if (installed.get("node_uuid"), str(installed.get("hw_id")), installed.get("runtime_mode")) != (
                    node_uuid, hw_id, runtime_mode) or runtime_mode != Params.runtime_mode or (
                    resolve_hw_id() != int(hw_id) or resolve_runtime_mode().mode != runtime_mode):
                raise ValueError("Installed identity changed; restart the presence owner")
            # Zero is the existing unassigned wire sentinel, not a configured slot.
            pos_id = config.pos_id if config is not None else 0
            detected_pos_id = config.detected_pos_id if config is not None else 0
        else:
            hw_id = str(config.hw_id)
            pos_id = config.pos_id
            detected_pos_id = config.detected_pos_id

        # Attempt to discover the Netbird IP that starts with "100."
        netbird_ip = self._get_netbird_ip()
        if not netbird_ip and config is not None:
            # Fallback to the IP from config if no netbird IP found
            netbird_ip = config.config.get('ip', 'unknown')

        # Get comprehensive network info for heartbeat
        assignment = read_runtime_swarm_assignment(active_only=True) if config is not None else None
        network_info = self._get_network_info()
        if native_lifecycle is not None and self._presence_identity is not None:
            network_info = {**network_info, 'native_lifecycle': {
                **native_lifecycle, 'node_uuid': node_uuid, 'hw_id': hw_id, 'runtime_mode': runtime_mode,
                **formation_readback(hw_id, assignment),
            }}
        if assignment and str(assignment.get("hw_id")) == hw_id and assignment.get("session_id"):
            try:
                self._log_swarm_network(hw_id, assignment, network_info)
            except Exception:
                logger.debug("Flight network observation could not be recorded", exc_info=True)

        report = (self._interface_report(hw_id, Params.runtime_mode, network_info, identity=installed)
                  if self._presence_identity is not None
                  else self._interface_report(hw_id, Params.runtime_mode, network_info))
        if report is not None:
            network_info = {**network_info, "enrollment_endpoints": report}
        data = {
            "hw_id": hw_id,
            "pos_id": pos_id,
            "detected_pos_id": detected_pos_id,
            "ip": netbird_ip,
            "timestamp": report["observed_at_ms"] if report is not None else int(time.time() * 1000),
            "network_info": network_info,  # Include network details
            "runtime_mode": Params.runtime_mode,
        }

        url = gcs_api_url(Params.gcs_heartbeat_endpoint, host=self.gcs_ip, port=self.gcs_port)
        # A stopped lifecycle cannot publish a slow observation acquired earlier.
        if self._stopped:
            return
        with self._configuration_lock:
            if self.drone_config is not config or self._native_lifecycle is not native_lifecycle:
                return
        if self._presence_identity is not None:
            latest = load_node_identity() or {}
            if (latest.get('node_uuid'), str(latest.get('hw_id')), latest.get('runtime_mode')) != self._presence_identity:
                raise ValueError("Installed identity changed during observation; restart presence")
        headers = gcs_auth_headers()
        camera_offer = self._camera_pairing.prepare(
            heartbeat_url=url, report=report, authorization=headers.get("Authorization"),
        )
        if camera_offer:
            data["network_info"] = {**network_info, "camera_pairing_available": True}
        logger.debug(f"Sending heartbeat to {url} with data={data}")
        
        try:
            resp = requests.post(url, json=data, headers=headers, auth=preserve_machine_auth,
                                 timeout=3, allow_redirects=False)
            if resp.status_code == 200:
                try:
                    receipt = resp.json()
                except ValueError:
                    receipt = None
                # A received request is not necessarily an accepted presence
                # update (for example a runtime-mode rejection). Older GCS
                # receipts omit accepted; preserve that compatibility only for
                # a valid acknowledgement object.
                if not isinstance(receipt, dict):
                    self._heartbeat_rejected(hw_id, 'Invalid heartbeat acknowledgement')
                    return
                if receipt.get('accepted', True) is not True or receipt.get('success', True) is not True:
                    self._heartbeat_rejected(hw_id, str(receipt.get('message') or 'Heartbeat was not accepted'))
                    return
                if (camera_offer and receipt.get("camera_pairing_pending") is True
                        and receipt.get("accepted") is True and receipt.get("success") is True):
                    self._camera_pairing.schedule(camera_offer)
                if not HeartbeatSender._gcs_connected:
                    HeartbeatSender._gcs_connected = True
                    HeartbeatSender._gcs_connection_error_logged = False
                    HeartbeatSender._gcs_rejection_reason = None
                    logger.info(f"Heartbeat connected to GCS: hw_id={hw_id}, ip={netbird_ip}")
                else:
                    logger.debug(f"Heartbeat OK: hw_id={hw_id}, ip={netbird_ip}")
            else:
                self._heartbeat_rejected(hw_id, f'HTTP {resp.status_code}: {resp.text}')
        except requests.RequestException as e:
            HeartbeatSender._gcs_connected = False
            HeartbeatSender._gcs_rejection_reason = None
            if not HeartbeatSender._gcs_connection_error_logged:
                HeartbeatSender._gcs_connection_error_logged = True
                logger.warning(f"GCS unreachable (will retry silently): {e}")
            else:
                logger.debug(f"Heartbeat request exception: {e}")

    def _heartbeat_rejected(self, hw_id, reason):
        HeartbeatSender._gcs_connected = False
        reason = reason[:400]
        if reason != HeartbeatSender._gcs_rejection_reason:
            logger.warning(f'Heartbeat not accepted by GCS: hw_id={hw_id}, reason={reason}')
            HeartbeatSender._gcs_rejection_reason = reason
        else:
            logger.debug(f'Heartbeat still not accepted by GCS: hw_id={hw_id}, reason={reason}')

    @staticmethod
    def _interface_report(hw_id, runtime_mode, network_info, *, identity=None):
        identity = (load_node_identity() or {}) if identity is None else identity
        if (not identity.get("node_uuid") or str(identity.get("hw_id")).strip() != hw_id
                or identity.get("runtime_mode") != runtime_mode):
            return None

        # NetworkManager can omit unmanaged interfaces, including NetBird's wt0.
        active = {
            link["interface"]: link.get("type")
            for link in network_info.get("active_links") or []
            if link.get("interface")
        }
        devices = {
            interface: "vpn" if kind == "vpn" else "lan"
            for interface, kind in active.items()
            if kind in {"wifi", "ethernet", "vpn"} and not interface.startswith("veth")
        }
        try:
            installed = netifaces.interfaces()
        except (ValueError, OSError):
            # Keep UUID attribution even when no interface can be observed.
            installed = []
        for interface in installed:
            if interface.startswith(("wt", "tun", "tap", "wg")):
                devices[interface] = "vpn"
            elif interface not in active and interface.startswith(("en", "eth", "wl")):
                devices[interface] = "lan"
        addresses = []
        for device in sorted(devices.keys() & set(installed)):
            try:
                rows = netifaces.ifaddresses(device).get(netifaces.AF_INET, [])
            except (ValueError, OSError):
                continue
            for row in rows:
                try:
                    entry = InterfaceAddress(interface=device, network=devices[device], ip=row.get("addr"))
                except ValueError:
                    continue
                if entry not in addresses and len(addresses) < 16:
                    addresses.append(entry)
        try:
            return EndpointReport(
                node_uuid=identity["node_uuid"], hw_id=hw_id, runtime_mode=runtime_mode,
                observed_at_ms=int(time.time() * 1000), addresses=addresses,
            ).model_dump()
        except ValueError:
            return None

    def _get_netbird_ip(self):
        """
        Inspects all network interfaces, searching for an IPv4 address
        that starts with the netbird prefix (e.g. 100.xxx).
        Returns None if no matching IP is found.
        """
        netbird_prefix = Params.netbird_ip_prefix  # e.g. "100."
        try:
            interfaces = netifaces.interfaces()
            for iface in interfaces:
                addrs = netifaces.ifaddresses(iface).get(netifaces.AF_INET, [])
                for addr_info in addrs:
                    ip_addr = addr_info.get('addr', '')
                    if ip_addr.startswith(netbird_prefix):
                        return ip_addr
            # No netbird IP found - this is expected in SITL/Docker
            return None
        except Exception as e:
            # Log once to avoid spam, use appropriate level for SITL
            if not HeartbeatSender._netbird_error_logged:
                HeartbeatSender._netbird_error_logged = True
                if Params.sim_mode:
                    logger.debug(f"Netbird IP not available (expected in SITL): {e}")
                else:
                    logger.warning(f"Failed to retrieve Netbird IP: {e}")
            return None

    @staticmethod
    def _log_swarm_network(hw_id, assignment, network_info):
        """Retain the local measurement even when delivery of this heartbeat fails."""
        observed = network_info.get("timestamp")
        if type(observed) is not int or observed <= 0:
            return
        fields = {"schema_version": 1, "event": "network_observation", "hw_id": hw_id,
                  "session_id": assignment["session_id"], "observed_at_ms": observed,
                  "wifi_observed_at_ms": observed, "wifi_status": "unavailable"}
        primary = network_info.get("primary_link") or {}
        wifi_links = [link for link in (network_info.get("active_links") or []) if link.get("type") == "wifi"]
        if not primary and len(wifi_links) > 1:
            fields["wifi_status"] = "ambiguous"
        # This is local primary-link evidence, independent of the station's socket path.
        signal = primary.get("signal_strength_percent")
        if primary.get("type") == "wifi" and primary.get("interface") and type(signal) is int and 0 <= signal <= 100:
            fields.update(wifi_status="reported", wifi_signal_percent=signal, wifi_interface=primary["interface"])
        swarm_link_logger.info("Smart Swarm network observation",
                               extra={"mds_drone_id": hw_id, "mds_extra": fields})

    def _get_network_info(self):
        """
        Fetch comprehensive network information for heartbeat.
        Returns Wi-Fi and Ethernet details with current status.
        """
        try:
            return build_network_info()

        except (subprocess.CalledProcessError, FileNotFoundError, OSError) as e:
            # nmcli not available - expected in SITL/Docker environments
            # Log once to avoid spam
            if not HeartbeatSender._network_info_error_logged:
                HeartbeatSender._network_info_error_logged = True
                if Params.sim_mode:
                    logger.debug(f"nmcli not available (expected in SITL): {e}")
                else:
                    logger.warning(f"Network info unavailable: {e}")
            return {
                "wifi": None,
                "ethernet": None,
                "timestamp": int(time.time() * 1000)
            }
        except Exception as e:
            # Unexpected errors still logged, but only once
            if not HeartbeatSender._network_info_error_logged:
                HeartbeatSender._network_info_error_logged = True
                logger.warning(f"Unexpected error getting network info: {e}")
            return {
                "wifi": None,
                "ethernet": None,
                "timestamp": int(time.time() * 1000)
            }
