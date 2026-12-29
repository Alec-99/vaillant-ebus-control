from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock
import json
from vaillant_control.settings import Settings
from vaillant_control.mqtt_api import topic
from main import ControllerService


def test_controller_accepts_commands_without_ebus(tmp_path):
    app = ControllerService(Settings(), tmp_path / "state.json")
    app.mqtt = MagicMock()
    assert app.handle(topic("control/climate/temperature/set"), "21.5")
    assert app.handle(topic("control/climate/mode/set"), "heat")
    app.publish_snapshot()
    results = {call.args[0]:call.args[1] for call in app.mqtt.publish.call_args_list}
    assert results[topic("state/climate/mode")] == "heat"
    assert results[topic("state/climate/action")] == "off"  # truly monitor-only
    assert json.loads(results[topic("state/runtime")])["write_enabled"] is False
    assert json.loads(results[topic("state/runtime")])["simulated_demand"] is False  # no sensors


def test_reject_retained_command(tmp_path):
    app = ControllerService(Settings(), tmp_path / "state.json")
    assert not app.handle(topic("control/climate/mode/set"), "heat", retained=True)
    assert app.mode == "off"


def test_reject_stale_sensor(tmp_path):
    app = ControllerService(Settings(), tmp_path / "state.json")
    assert not app.handle(topic("input/room"), json.dumps({"value_c":20,"observed_at":"2020-01-01T00:00:00Z","source":"test"}))


def test_unknown_topic_not_accepted(tmp_path):
    app = ControllerService(Settings(), tmp_path / "state.json")
    assert not app.handle(topic("raw/ebus/write"), "deadbeef")


def test_readonly_client_allowlist():
    from vaillant_control.ebusd_client import request, safe_value
    import pytest
    with pytest.raises(ValueError): request("SetMode")
    assert safe_value("FlowTemp", "34.06;ok") == "34.06"
    assert safe_value("ReturnTemp", "-60.44;cutoff") is None
    assert safe_value("WP", "ERR: not found") is None


def test_ebusd_launcher_off_by_default():
    from run_ebusd import build_args
    assert build_args(Settings(), None) is None
    s = Settings.from_mapping({"enable_bus":True, "network_device":"enh:192.0.2.128:9999"})
    args = build_args(s, None)
    assert "--readonly" in args
    assert "--pollinterval=0" in args
    assert not any(arg.startswith("--scanconfig") for arg in args)
    assert all("SetMode" not in arg and "--accesslevel=*" not in arg for arg in args)


def test_stale_temperature_state_clears_retained_mqtt_value(tmp_path):
    from datetime import datetime, timezone, timedelta
    from vaillant_control.algorithm import Reading
    from vaillant_control.mqtt_api import topic
    app = ControllerService(Settings(), tmp_path / "state.json")
    app.mqtt = MagicMock()
    app.room = Reading(22.0, datetime.now(timezone.utc) - timedelta(hours=1), "test")
    app.outdoor = Reading(5.0, datetime.now(timezone.utc) - timedelta(hours=1), "test")
    app.publish_snapshot()
    results = {call.args[0]: call for call in app.mqtt.publish.call_args_list}
    assert results[topic("state/climate/current_temperature")].args[1] == ""
    assert results[topic("state/weather/outdoor")].args[1] == ""
    assert results[topic("state/climate/current_temperature")].kwargs["retain"] is True


def _fixture(clock):
    from unittest.mock import patch
    with patch("main.load_intent", return_value=("heat", 21)):
        app = ControllerService(Settings(room_ki=0.01), None, clock=clock)
    app.mqtt = MagicMock()
    return app


def _reading(now, **updates):
    return json.dumps({"source": "fixture", "value_c": 18, "observed_at": now.isoformat(),
                       "quality": "ok"} | updates).encode()


def _sent(app, suffix):
    return next(c.args[1] for c in reversed(app.mqtt.publish.call_args_list)
                if c.args[0] == topic("state/" + suffix))


def test_watermark_fault_replay_and_recovery_both_roles():
    from datetime import timedelta
    for role, scalar in (("room", "climate/current_temperature"), ("outdoor", "weather/outdoor")):
        now = datetime(2026, 12, 1, tzinfo=timezone.utc)
        path = topic("input/" + role)
        app = _fixture(lambda: now)
        assert not app.handle(path, _reading(now), retained=True)
        for key in ("room", "outdoor"):
            assert app.handle(topic("input/" + key), _reading(now))
        app.publish_snapshot()
        original = now
        now += timedelta(seconds=5)
        app.publish_snapshot()
        assert app.thermostat.integral > 0 and app.thermostat.last_heat_demand
        for bad in (b'null', b'\xff', b'x' * 8193, b'[' * 2000, b'{"value_c":1e999}',
                    _reading(now, source="other", quality="error"),
                    _reading(original - timedelta(seconds=500), value_c=6),
                    _reading(original.astimezone(timezone(timedelta(hours=1))), value_c=4)):
            assert not app.handle(path, bad)
            assert getattr(app, role).value_c == 18
        assert app.handle(path, _reading(now, value_c=None, quality="error"))
        assert app.thermostat.integral == 0 and not app.thermostat.last_heat_demand
        app.publish_snapshot()
        runtime = json.loads(_sent(app, "runtime"))
        assert runtime["sensors"][role]["reason"] == "quality"
        assert not runtime["simulated_demand"] and runtime["simulated_flow_c"] is None
        assert _sent(app, scalar) == _sent(app, "heatcurve/desired_flow_c") == ""
        assert not app.handle(path, _reading(original + timedelta(seconds=1)))
        assert not app.handle(path, _reading(now))
        assert not app.handle(path, _reading(now + timedelta(seconds=1), source="other"))
        assert getattr(app, role) is None
        now += timedelta(seconds=2)
        assert app.handle(path, _reading(now))
        app.publish_snapshot()
        assert json.loads(_sent(app, "runtime"))["simulated_demand"]
        assert _sent(app, scalar) == "18.0"


def test_silence_rollback_and_unusable_input():
    from datetime import timedelta
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    room = topic("input/room")
    for age in (-31, -30, 600, 601):
        app = _fixture(lambda: now)
        assert app.handle(room, _reading(now - timedelta(seconds=age))) == (-30 <= age <= 600)
    app = _fixture(lambda: now)
    assert app.handle(room, _reading(now))
    assert app.handle(topic("input/outdoor"), _reading(now - timedelta(seconds=121)))
    app.publish_snapshot()
    assert json.loads(_sent(app, "runtime"))["reason"] == "sensor-pair-skew"
    now += timedelta(seconds=601)
    app.mqtt.reset_mock()
    app.publish_snapshot(expiry_only=True)
    assert _sent(app, "weather/outdoor") == _sent(app, "climate/current_temperature") == ""
    assert not any(c.args[0].endswith(("telemetry", "telemetry_v2")) for c in app.mqtt.publish.call_args_list)
    assert json.loads(_sent(app, "runtime"))["sensors"]["room"]["reason"] == "expired"
    assert app.handle(room, _reading(now))
    now -= timedelta(seconds=1)
    app.publish_snapshot()
    assert app.room is None and app.reasons["room"] == "clock-rollback"
    now += timedelta(seconds=1)
    assert not app.handle(room, _reading(now))
    for delta, reason in (({"value_c": 78}, "value"), ({"value_c": float("nan")}, "value"),
                          ({"unit": "F"}, "unit"), ({}, "missing-quality")):
        now += timedelta(seconds=1)
        assert app.handle(room, _reading(now))
        now += timedelta(seconds=1)
        msg = json.loads(_reading(now, **delta))
        if not delta:
            del msg["quality"]
        assert app.handle(room, json.dumps(msg))
        assert app.room is None and app.reasons["room"] == reason


def test_slow_batch_does_not_replace_newer_retained_or_flat_data():
    from datetime import timedelta
    from unittest.mock import patch
    from vaillant_control.telemetry import capture
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    app = _fixture(lambda: now)
    app.settings = Settings(enable_bus=True)
    older = capture(bus_enabled=True, reader=lambda _: "23;ok", now=now)
    newer = capture(bus_enabled=True, reader=lambda _: "35;ok", now=now + timedelta(seconds=1))
    with patch("main.capture", side_effect=[newer, older]):
        app.publish_snapshot()
        app.publish_snapshot()
    assert json.loads(_sent(app, "boiler/diagnostics"))["FlowTemp"] == "35.0"
    assert json.loads(_sent(app, "boiler/telemetry_v2")) == newer
    assert app.rejections["other-batch-replay"] == 1


def test_legacy_and_changed_only_input_never_renews_observation_or_demand():
    from datetime import timedelta
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    app = _fixture(lambda: now)
    room, outdoor = topic("input/room"), topic("input/outdoor")
    old = json.loads(_reading(now))
    del old["quality"]
    assert not app.handle(room, json.dumps(old))
    assert app.rejections["room-missing-quality"] == 1 and app.room is None
    assert "room" not in app.sources and "room" not in app.observed
    assert not app.handle(room, json.dumps(old | {"observed_at": None}))
    assert app.rejections["room-timestamp"] == 1
    assert not app.handle(room, _reading(now - timedelta(seconds=601)))
    assert app.rejections["room-age"] == 1
    assert app.handle(room, _reading(now)) and app.handle(outdoor, _reading(now))
    app.publish_snapshot()
    assert json.loads(_sent(app, "runtime"))["simulated_demand"]
    saved = now
    now += timedelta(seconds=121)
    assert not app.handle(outdoor, _reading(saved))
    assert app.rejections["outdoor-replay"] == 1
    assert app.handle(room, _reading(now))
    app.publish_snapshot()
    assert json.loads(_sent(app, "runtime"))["reason"] == "sensor-pair-skew"
    assert not json.loads(_sent(app, "runtime"))["simulated_demand"]
    now += timedelta(seconds=1)
    old["observed_at"] = now.isoformat()
    assert app.handle(room, json.dumps(old))  # newer pinned-source fault, not usable
    assert app.room is None and app.reasons["room"] == "missing-quality"
    app.publish_snapshot()
    assert not json.loads(_sent(app, "runtime"))["simulated_demand"]
    assert not app.handle(room, _reading(now))  # same fault timestamp cannot restore
    now += timedelta(seconds=1)
    assert app.handle(room, _reading(now)) and app.handle(outdoor, _reading(now))
    app.publish_snapshot()
    assert json.loads(_sent(app, "runtime"))["simulated_demand"]
