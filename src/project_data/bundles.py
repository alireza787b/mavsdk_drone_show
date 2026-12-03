"""Scoped, bounded project ZIP interchange; never extracts paths or adopts data.

The v2 manifest carries explicit heads, their pinned revision closure and only
reachable immutable objects. V1 is an explicit singleton adapter. Import creates
a new project transaction after all verification; failed imports may leave
unreferenced objects, never partial project heads. Bundles are
data transport, not signed artifacts, deployment instructions or flight approval.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import stat
import struct
import tempfile
import uuid
import zipfile
import zlib
from contextlib import ExitStack, contextmanager
from pathlib import Path

from .bundle_manifest import BundleError, BundleSizeLimit, validate_manifest
from .contracts import PayloadTooLarge, canonical_bytes, content_digest, digest, label
from .custom_show_csv import CustomShowError
from .custom_show_schema import CUSTOM_SHOW_DOMAIN, verify_custom_show_artifacts
from .parameter_profile import PARAMETER_PROFILE_DOMAIN
from .revision_graph import reference_key
from .settings_preset import SETTINGS_PRESET_DOMAIN
from .show_artifacts import verify_show_artifacts
from .show_package_schema import SHOW_DOMAIN, ShowPackageError
from .swarm_trajectory_schema import SWARM_TRAJECTORY_DOMAIN


MAX_MANIFEST_BYTES = 1024 * 1024
MAX_ASSET_BYTES = 256 * 1024 * 1024
MAX_TOTAL_ASSET_BYTES = 1024 * 1024 * 1024
MAX_OBJECTS = 10_000
MAX_RESOURCES = 1_000
_CHUNK_BYTES = 1024 * 1024


class BundleSnapshotMismatch(BundleError):
    """A valid expected digest identifies a different manifest."""


@contextmanager
def _parent(path: Path):
    if os.name != "posix" or not hasattr(os, "O_NOFOLLOW"):
        raise BundleError("Portable bundles require POSIX no-follow filesystem operations")
    path = Path(path)
    if ".." in path.parts or not path.name:
        raise BundleError("Unsafe bundle path")
    path = Path(os.path.abspath(path))
    with ExitStack() as stack:
        descriptor = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        stack.callback(os.close, descriptor)
        for part in path.parent.parts[1:]:
            descriptor = os.open(
                part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                dir_fd=descriptor,
            )
            stack.callback(os.close, descriptor)
        yield descriptor, path.name


def _manifest_bytes(manifest):
    try:
        raw = canonical_bytes(manifest)
    except PayloadTooLarge:
        raise BundleError("Bundle manifest exceeds its size limit") from None
    if len(raw) > MAX_MANIFEST_BYTES:
        raise BundleError("Bundle manifest exceeds its size limit")
    return raw


def _validate_manifest(service, manifest, *, max_total_asset_bytes=None):
    return validate_manifest(
        service, manifest, max_resources=MAX_RESOURCES, max_objects=MAX_OBJECTS,
        max_asset_bytes=MAX_ASSET_BYTES, max_total_asset_bytes=(
            MAX_TOTAL_ASSET_BYTES if max_total_asset_bytes is None else min(MAX_TOTAL_ASSET_BYTES, max_total_asset_bytes)
        ),
    )


def _graph_identity(resources, heads):
    revisions = [
        [*reference_key(row), content_digest(row["payload"], tuple(row["assets"]), row["references"])]
        for row in sorted(resources, key=reference_key)
    ]
    return {"heads": sorted(heads, key=reference_key), "revisions": revisions}


def _portable_content_digest(resources, heads, sizes) -> str:
    """Fingerprint the validated graph, independent of the enclosing project."""
    return hashlib.sha256(canonical_bytes({
        "format": "mds-portable-content-v1", **_graph_identity(resources, heads),
        "objects": [[checksum, sizes[checksum]] for checksum in sorted(sizes)],
    })).hexdigest()


def backup_selection_tag(name, resources, heads) -> str:
    """Bind a reviewed backup to its restored name, complete graph, and pinned object hashes."""
    encoded = canonical_bytes({"name": name, **_graph_identity(resources, heads)})
    return f'"backup:{hashlib.sha256(encoded).hexdigest()}"'


def _export_manifest(project: dict, resources: list[dict], heads: list[dict], assets: list[dict]) -> dict:
    return {
        "format": "mds-project", "format_version": 2,
        "project": {key: project[key] for key in ("project_id", "name")}, "heads": heads,
        "resources": sorted(resources, key=reference_key), "assets": assets,
    }


def inline_resource_bundle(project_id: str, name: str, domain: str, payload: dict, *,
                           with_review_tag: bool = False) -> bytes | tuple[bytes, str]:
    """Package one typed, asset-free resource without initializing a project store."""
    from .service import ProjectService

    pointer = {"domain": domain, "resource_id": "default", "revision": 1}
    resource = {**pointer, "digest": content_digest(payload, ()), "payload": payload, "assets": [], "references": []}
    manifest = _export_manifest({"project_id": project_id, "name": name}, [resource], [pointer], [])
    _validate_manifest(ProjectService, manifest)
    raw = _manifest_bytes(manifest)
    with io.BytesIO() as buffer:
        with zipfile.ZipFile(buffer, "w", allowZip64=False) as archive:
            archive.writestr(zipfile.ZipInfo("manifest.json"), raw)
        contents = buffer.getvalue()
        if with_review_tag:
            return contents, backup_selection_tag(name, [resource], [pointer])
        return contents


def _object_inventory(checksums, size):
    return [{"sha256": checksum, "size_bytes": size(checksum)} for checksum in sorted(checksums)]


def export_project(service, project_id: str, destination: Path, *, max_archive_bytes: int | None = None) -> dict:
    """Publish a new, durable no-clobber archive of one current snapshot.

    An fsync failure after publication may leave a complete archive without a
    success receipt. No existing destination is ever replaced or rolled back.
    """
    snapshot = service.snapshot(project_id, verify_assets=False)
    resources = [{
        key: row[key] for key in ("domain", "resource_id", "revision", "digest", "payload", "assets", "references")
    } for row in snapshot["resources"]]
    references = sorted({value for row in resources for value in row["assets"]})
    assets = _object_inventory(references, service.assets.size)
    manifest = _export_manifest(snapshot["project"], resources, snapshot["heads"], assets)
    prepared, heads, sizes = _validate_manifest(service, manifest)
    raw = _manifest_bytes(manifest)
    if max_archive_bytes is not None and len(raw) + sum(sizes.values()) > max_archive_bytes:
        raise BundleSizeLimit("Project exceeds the archive size limit")
    portable_digest = _portable_content_digest(prepared, heads, sizes)
    with _parent(destination) as (parent_fd, name):
        try:
            os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise FileExistsError("Bundle destination already exists")
        stage = f".mds-bundle-{uuid.uuid4().hex}.tmp"
        descriptor = os.open(stage, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                             0o600, dir_fd=parent_fd)
        try:
            try:
                handle = os.fdopen(descriptor, "w+b")
            except BaseException:
                os.close(descriptor)
                raise
            with handle:
                with zipfile.ZipFile(handle, "w", compression=zipfile.ZIP_STORED, allowZip64=False) as archive:
                    archive.writestr("manifest.json", raw)
                    for checksum in references:
                        with service.assets.open(checksum) as source, archive.open(f"objects/{checksum}", "w") as target:
                            copied, hasher = 0, hashlib.sha256()
                            expected_size = sizes[checksum]
                            while chunk := source.read(min(_CHUNK_BYTES, expected_size - copied + 1)):
                                copied += len(chunk)
                                if copied > expected_size:
                                    raise BundleError("Object changed during export")
                                target.write(chunk)
                                hasher.update(chunk)
                            if copied != expected_size or hasher.hexdigest() != checksum:
                                raise BundleError("Object changed during export")
                handle.flush()
                size = os.fstat(handle.fileno()).st_size
                if max_archive_bytes is not None and size > max_archive_bytes:
                    raise BundleSizeLimit("Project exceeds the archive size limit")
                os.fsync(handle.fileno())
            os.fsync(parent_fd)
            os.link(stage, name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd, follow_symlinks=False)
            os.fsync(parent_fd)
        finally:
            os.unlink(stage, dir_fd=parent_fd)
            os.fsync(parent_fd)
    return {"project_id": project_id, "resource_count": len(resources), "head_count": len(snapshot["heads"]),
            "asset_count": len(references), "portable_content_digest": portable_digest,
            "source_snapshot_digest": hashlib.sha256(raw).hexdigest(), "size_bytes": size,
            "destination": str(destination)}


def _check_container(handle, *, size_bytes=None, max_entries=None):
    """Bound central-directory allocation before ZipFile parses any entries."""
    size = os.fstat(handle.fileno()).st_size if size_bytes is None else size_bytes
    max_entries = MAX_OBJECTS + 1 if max_entries is None else max_entries
    max_central = max_entries * 1024
    if size > MAX_TOTAL_ASSET_BYTES + MAX_MANIFEST_BYTES + max_central + 1024 * 1024:
        raise BundleError("Bundle archive exceeds its size limit")
    handle.seek(0)
    if handle.read(4) != b"PK\x03\x04":
        raise BundleError("Invalid bundle ZIP header")
    handle.seek(max(0, size - 65557))
    tail = handle.read(65557)
    offset = tail.rfind(b"PK\x05\x06")
    if offset < 0 or len(tail) - offset < 22:
        raise BundleError("Missing bundle ZIP directory")
    _, disk, directory_disk, disk_count, count, directory_size, directory_offset, comment = struct.unpack(
        "<4s4H2LH", tail[offset:offset + 22],
    )
    if (disk or directory_disk or disk_count != count or not 1 <= count <= max_entries
            or directory_size > max_central or directory_offset + directory_size != size - len(tail) + offset
            or len(tail) - offset != 22 + comment):
        raise BundleError("Unsupported or excessive ZIP directory")
    # Do not trust EOCD's claimed count to bound ZipFile's object allocation:
    # ZipFile parses the whole directory even when that count under-reports it.
    handle.seek(directory_offset)
    consumed, actual_count = 0, 0
    while consumed < directory_size:
        header = handle.read(46)
        if len(header) != 46 or header[:4] != b"PK\x01\x02":
            raise BundleError("Invalid ZIP central-directory entry")
        name_size, extra_size, comment_size = struct.unpack_from("<3H", header, 28)
        entry_size = 46 + name_size + extra_size + comment_size
        consumed += entry_size
        actual_count += 1
        if consumed > directory_size or actual_count > max_entries:
            raise BundleError("ZIP directory exceeds its declared bounds")
        handle.seek(entry_size - 46, os.SEEK_CUR)
    if actual_count != count:
        raise BundleError("ZIP central-directory count does not match its entries")
    handle.seek(0)


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise BundleError("Duplicate manifest JSON key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise BundleError("Nonfinite manifest JSON value")


def _read_manifest(archive, members):
    info = members.get("manifest.json")
    if info is None or info.file_size > MAX_MANIFEST_BYTES:
        raise BundleError("Missing or oversized bundle manifest")
    with archive.open(info) as source:
        raw = source.read(MAX_MANIFEST_BYTES + 1)
    if len(raw) != info.file_size or len(raw) > MAX_MANIFEST_BYTES:
        raise BundleError("Invalid bundle manifest size")
    try:
        manifest = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_reject_constant)
        _manifest_bytes(manifest)  # Finite, bounded-depth JSON including float overflow.
    except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError) as exc:
        raise BundleError("Invalid strict bundle manifest JSON") from exc
    return manifest, raw


def _members(archive):
    entries = archive.infolist()
    if len(entries) > MAX_OBJECTS + 1:
        raise BundleError("Bundle member count exceeds its limit")
    found, folded = {}, set()
    for item in entries:
        name = item.filename
        if name != item.orig_filename or name.casefold() in folded:
            raise BundleError("Duplicate or ambiguous bundle member name")
        folded.add(name.casefold())
        if name != "manifest.json":
            if not name.startswith("objects/"):
                raise BundleError("Unexpected bundle member path")
            digest(name[len("objects/"):])
        kind = stat.S_IFMT(item.external_attr >> 16)
        if item.is_dir() or item.external_attr & 0x10 or kind not in (0, stat.S_IFREG):
            raise BundleError("Bundle members must be regular files")
        if item.flag_bits & (0x1 | 0x40):
            raise BundleError("Encrypted bundle members are unsupported")
        if item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise BundleError("Unsupported bundle compression")
        if item.extract_version > 20 or item.volume:
            raise BundleError("Unsupported ZIP extension or multipart member")
        if item.file_size < 0 or item.file_size > max(MAX_ASSET_BYTES, MAX_MANIFEST_BYTES):
            raise BundleError("Bundle member exceeds its size limit")
        found[name] = item
    return found


def _verify_show_objects(archive, members, resources):
    for resource in resources:
        standard = resource["domain"] == SHOW_DOMAIN
        if not standard and resource["domain"] != CUSTOM_SHOW_DOMAIN:
            continue
        data = resource["payload"]["data"]

        @contextmanager
        def open_asset(asset):
            with archive.open(members[f"objects/{asset['sha256']}"]) as stream:
                if standard and asset is data["source"]:
                    # The embedded archive requires random access. Spooling
                    # avoids repeatedly decompressing the enclosing ZIP member.
                    with tempfile.SpooledTemporaryFile(max_size=8 * _CHUNK_BYTES) as staged:
                        shutil.copyfileobj(stream, staged, length=_CHUNK_BYTES)
                        staged.seek(0)
                        yield staged
                else:
                    yield stream

        try:
            if standard:
                verify_show_artifacts(data, open_asset)
            else:
                verify_custom_show_artifacts(data, open_asset)
        except ShowPackageError as exc:
            raise BundleError("Invalid standard SkyBrush show artifacts") from exc
        except CustomShowError as exc:
            raise BundleError("Invalid Custom Show artifacts") from exc


def _read_bundle(validator, source, consume_object, *, expected_snapshot_digest, max_total_asset_bytes=None,
                 verify_show_objects=False):
    if expected_snapshot_digest is not None:
        digest(expected_snapshot_digest)
    with _parent(source) as (parent_fd, filename):
        descriptor = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                             dir_fd=parent_fd)
        try:
            before = os.fstat(descriptor)
            if not stat.S_ISREG(before.st_mode):
                raise BundleError("Bundle source must be a regular file")
            handle = os.fdopen(descriptor, "rb")
        except BaseException:
            os.close(descriptor)
            raise
        with handle:
            try:
                _check_container(handle)
                with zipfile.ZipFile(handle, "r", allowZip64=False) as archive:
                    members = _members(archive)
                    manifest, raw = _read_manifest(archive, members)
                    snapshot_digest = hashlib.sha256(raw).hexdigest()
                    if expected_snapshot_digest is not None and snapshot_digest != expected_snapshot_digest:
                        raise BundleSnapshotMismatch("Bundle manifest differs from the expected snapshot digest")
                    prepared, heads, sizes = _validate_manifest(
                        validator, manifest, max_total_asset_bytes=max_total_asset_bytes,
                    )
                    if set(members) != {"manifest.json"} | {f"objects/{value}" for value in sizes}:
                        raise BundleError("ZIP members must exactly match the manifest")
                    for checksum, expected_size in sizes.items():
                        item = members[f"objects/{checksum}"]
                        if item.file_size != expected_size:
                            raise BundleError("ZIP object size differs from manifest")
                    for checksum, expected_size in sizes.items():
                        with archive.open(members[f"objects/{checksum}"]) as stream:
                            consume_object(stream, checksum, expected_size)
                    if verify_show_objects:
                        _verify_show_objects(archive, members, prepared)
                after = os.fstat(handle.fileno())
                if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                    after.st_size, after.st_mtime_ns, after.st_ctime_ns,
                ):
                    raise BundleError("Bundle source changed during verification")
            except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, RuntimeError,
                    NotImplementedError, zlib.error) as exc:
                raise BundleError("Invalid or unsupported bundle ZIP content") from exc
    return manifest, prepared, heads, sizes, snapshot_digest


def _verify_object(stream, checksum, expected_size):
    hasher = hashlib.sha256()
    size = 0
    while chunk := stream.read(min(_CHUNK_BYTES, expected_size - size + 1)):
        size += len(chunk)
        if size > expected_size:
            raise BundleError("ZIP object exceeds its declared size")
        hasher.update(chunk)
    if size != expected_size or hasher.hexdigest() != checksum:
        raise BundleError("ZIP object bytes differ from manifest identity")


def verify_project_bundle(source: Path, *, expected_snapshot_digest: str | None = None,
                          max_total_asset_bytes: int | None = None, workspace_preview: bool = False) -> dict:
    """Verify a portable bundle without constructing a store or returning its data."""
    from .service import ProjectService

    manifest, prepared, heads, sizes, snapshot_digest = _read_bundle(
        ProjectService, source, _verify_object, expected_snapshot_digest=expected_snapshot_digest,
        max_total_asset_bytes=max_total_asset_bytes, verify_show_objects=True,
    )
    details = {}
    if workspace_preview:
        head = next((row for row in heads if row["domain"] == "fleet-plan" and row["resource_id"] == "default"), None)
        if head is None:
            raise BundleError("This backup has no default fleet plan")
        payloads = {reference_key(row): row["payload"]["data"] for row in prepared}
        plan = payloads[reference_key(head)]
        details = {"name": manifest["project"]["name"],
                   "candidate_etag": backup_selection_tag(manifest["project"]["name"], prepared, heads),
                   "aircraft_count": len(plan["fleet"]),
                   "swarm_count": len(plan["swarm"])}
        show_head = next((row for row in heads if row["domain"] == SHOW_DOMAIN), None)
        if show_head is not None:
            show = payloads[reference_key(show_head)]
            details["standard_show"] = {"filename": show["filename"], "slot_count": len(show["slots"])}
        custom_head = next((row for row in heads if row["domain"] == CUSTOM_SHOW_DOMAIN), None)
        if custom_head is not None:
            custom = payloads[reference_key(custom_head)]
            details["custom_show"] = {"filename": custom["filename"], "path_count": custom["summary"]["path_count"],
                                      "row_count": custom["summary"]["row_count"]}
        trajectory_heads = [row for row in heads if row["domain"] == SWARM_TRAJECTORY_DOMAIN]
        details["swarm_trajectory_count"] = len(trajectory_heads)
        trajectory_head = (trajectory_heads[0] if len(trajectory_heads) == 1 else
                           next((row for row in trajectory_heads if row["resource_id"] == "default"), None))
        if trajectory_head is not None:
            trajectory = payloads[reference_key(trajectory_head)]
            details["swarm_trajectory"] = {"name": trajectory["name"],
                                           "waypoint_count": len(trajectory["route"]["waypoints"])}
        profile_count = sum(head["domain"] == PARAMETER_PROFILE_DOMAIN for head in heads)
        if profile_count:
            details["parameter_profile_count"] = profile_count
        for head in heads:
            if head["domain"] == SETTINGS_PRESET_DOMAIN:
                preset = payloads[reference_key(head)]
                count_key = "gcs_override_count" if preset["scope"] == "gcs" else "override_count"
                details.setdefault("settings_preset", {"override_count": 0})[count_key] = len(preset["entries"])
    return {**details, "format_version": manifest["format_version"], "head_count": len(heads),
            "resource_count": len(prepared), "asset_count": len(sizes),
            "asset_bytes": sum(sizes.values()), "source_snapshot_digest": snapshot_digest,
            "portable_content_digest": _portable_content_digest(prepared, heads, sizes)}


def import_project(service, source: Path, *, actor: str, name: str | None = None,
                   expected_snapshot_digest: str | None = None, new_project_id: str | None = None) -> dict:
    """Verify a portable bundle and atomically create a new, inactive project."""
    actor = label(actor, maximum=128)
    if name is not None:
        name = label(name)

    def store_object(stream, checksum, expected_size):
        stored = service.assets.put(stream, max_bytes=max(1, expected_size))
        if stored.sha256 != checksum or stored.size_bytes != expected_size:
            raise BundleError("ZIP object bytes differ from manifest identity")

    manifest, prepared, heads, _, snapshot_digest = _read_bundle(
        service, source, store_object, expected_snapshot_digest=expected_snapshot_digest,
    )
    try:
        return service.import_graph_snapshot(
            name if name is not None else manifest["project"]["name"], prepared, heads, actor=actor,
            source_project_id=manifest["project"]["project_id"],
            source_snapshot_digest=snapshot_digest,
            new_project_id=new_project_id,
        )
    except ShowPackageError as exc:
        raise BundleError("Invalid standard SkyBrush show artifacts") from exc
    except CustomShowError as exc:
        raise BundleError("Invalid Custom Show artifacts") from exc
