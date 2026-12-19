"""The native acceptance tool never replays an uncertain return request."""
import pytest

from tools.validate_swarm_return_runtime import ROUTE, monitor_return


class Client:
    base_url = "http://127.0.0.1:0"
    def __init__(self, *, mode="sitl", shifted=False, lost=False):
        self.mode, self.shifted, self.lost = mode, shifted, lost
        self.posts = []

    def post_json(self, path, payload):
        self.posts.append((path, payload))
        if path.endswith("/preview"):
            return {"target_drone_ids": ["1", "2"], "destination": "original_launch_spots",
                    "plan_id": "plan", "radius_m": 0.8, "max_duration_sec": 600,
                    "pads": [{"hw_id": hw, "latitude": 47., "longitude": 8.} for hw in ["1", "2"]]}
        self.key = payload["idempotency_key"]
        if self.lost:
            raise RuntimeError("Reply lost")
        return self.job()

    def job(self):
        return {"return_id": "return", "idempotency_key": self.key, "target_drone_ids": ["1", "2"],
                "state": "completed", "landed_hw_ids": ["1", "2"]}

    def get_json(self, path, **kwargs):
        if path.startswith(ROUTE):
            return self.job()
        if path.endswith("/telemetry"):
            return {"telemetry": {hw: {"is_armed": False, "landed_state": 1,
                    "position_lat": 47. + (0.001 if self.shifted else 0), "position_long": 8.}
                    for hw in ["1", "2"]}}
        return {"mode": self.mode, "configured_mode": self.mode,
                "configured_sim_mode": self.mode == "sitl", "restart_required": False}


def test_missing_reply_uses_lookup_without_replaying_return(tmp_path):
    client = Client(lost=True)
    assert monitor_return(client, ["1", "2"], tmp_path)["passed"]
    assert [path for path, _ in client.posts] == [ROUTE + "/preview", ROUTE]


def test_native_landing_at_the_wrong_pad_is_not_a_pass(tmp_path):
    with pytest.raises(RuntimeError, match="outside"):
        monitor_return(Client(shifted=True), ["1", "2"], tmp_path)


def test_real_runtime_is_refused_before_any_actuation(tmp_path):
    client = Client(mode="real")
    with pytest.raises(RuntimeError, match="Refusing SITL"):
        monitor_return(client, ["1", "2"], tmp_path)
    assert client.posts == []

def test_default_observation_window_follows_reviewed_operation(monkeypatch, tmp_path):
    import tools.validate_swarm_return_runtime as validator
    from types import SimpleNamespace
    ticks=iter([0., 605.])
    monkeypatch.setattr(validator,"time",SimpleNamespace(monotonic=lambda:next(ticks),time=lambda:0.))
    assert monitor_return(Client(),["1","2"],tmp_path)["passed"]
    ticks=iter([0., 605.])
    with pytest.raises(RuntimeError,match="deadline"):
        monitor_return(Client(),["1","2"],tmp_path,timeout=360)
