import json
import os
import sys
import time
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.web_bridge import WebBridgeServer
from telescope_bridge import BridgeCore, Config, SimLink


class MockCore:
    def __init__(self):
        self.link = SimLink()
        self.link.open()
        self.mount_az = 180.0
        self.mount_alt = 45.0
        self.mount_ra = 120.0
        self.mount_dec = 25.0
        self.target_name = "Jupiter"
        self.target_type = "Planet"
        self.target_az = 180.0
        self.target_alt = 45.0
        self.last_sun_distance_deg = 85.0
        self.solar_filter_confirmed = False
        self.cable_wrap_turns = 0.25
        self.focus_pos = 100
        self.is_slewing = False
        self.is_tracking = True
        self.tracking_rate_name = "Sidereal"
        self.stopped = False

    def emergency_stop(self):
        self.stopped = True
        self.is_slewing = False
        self.is_tracking = False

    def slew_to_altaz(self, az, alt, target_name="Target"):
        self.mount_az = az
        self.mount_alt = alt
        self.target_name = target_name
        return True, f"Slew to {target_name} ok"

    def jog_axis(self, axis, dir_sign, deg):
        if axis == "az":
            self.mount_az += dir_sign * deg
        elif axis == "alt":
            self.mount_alt += dir_sign * deg
        return True

    def set_tracking_rate(self, rate):
        self.tracking_rate_name = rate

    def set_tracking(self, enable):
        self.is_tracking = enable

    def unwind_cable(self):
        self.mount_az = 0.0
        self.cable_wrap_turns = 0.0

    def move_focus(self, steps):
        self.focus_pos += steps

    def park_mount(self):
        self.mount_az = 0.0
        self.mount_alt = 0.0

    def sync_to_target(self):
        pass


class TestWebBridge(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.core = MockCore()
        cls.port = 18088
        cls.server = WebBridgeServer(cls.core, host="127.0.0.1", port=cls.port, auth_token="secret123")
        cls.server.start()
        time.sleep(0.2)

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        cls.core.link.close()

    def test_get_telemetry_and_cors(self):
        url = f"http://127.0.0.1:{self.server.port}/api/telemetry"
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), "*")
            self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
            data = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(data["connected"])
            self.assertEqual(data["az_deg"], 180.0)
            self.assertEqual(data["alt_deg"], 45.0)
            self.assertEqual(data["target_name"], "Jupiter")

    def test_auth_rejection(self):
        url = f"http://127.0.0.1:{self.server.port}/api/mount/stop"
        req = urllib.request.Request(url, data=b"{}", headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req)
        self.assertEqual(ctx.exception.code, 401)

    def test_oversized_payload_rejected(self):
        url = f"http://127.0.0.1:{self.server.port}/api/mount/stop"
        oversized = b"x" * 70000
        req = urllib.request.Request(
            url,
            data=oversized,
            headers={"Content-Type": "application/json", "Authorization": "Bearer secret123"},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req)
        self.assertEqual(ctx.exception.code, 413)

    def test_post_stop_command(self):
        url = f"http://127.0.0.1:{self.server.port}/api/mount/stop"
        req = urllib.request.Request(
            url,
            data=b"{}",
            headers={"Content-Type": "application/json", "Authorization": "Bearer secret123"},
        )
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(data["success"])
            self.assertTrue(self.core.stopped)

    def test_post_goto_command(self):
        url = f"http://127.0.0.1:{self.server.port}/api/mount/goto"
        payload = json.dumps({"name": "Vega", "az": 270.5, "alt": 60.0}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json", "Authorization": "Bearer secret123"},
        )
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(data["success"])
            self.assertEqual(self.core.mount_az, 270.5)
            self.assertEqual(self.core.mount_alt, 60.0)
            self.assertEqual(self.core.target_name, "Vega")


class TestWebBridgeRealCoreIntegration(unittest.TestCase):
    """End-to-end integration test verifying WebBridgeServer directly against real BridgeCore + SimLink."""

    @classmethod
    def setUpClass(cls):
        cfg = Config()
        cfg["log_csv"] = False
        cfg["speed_az"] = 1000
        cfg["speed_alt"] = 1000
        cls.link = SimLink(cfg)
        cls.core = BridgeCore(config=cfg, link=cls.link)
        cls.core.connect(simulate=True)
        cls.token = "real-core-token"
        cls.server = WebBridgeServer(cls.core, host="127.0.0.1", port=18099, auth_token=cls.token)
        cls.server.start()
        time.sleep(0.2)

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        cls.core.disconnect()

    def _post(self, action: str, body: dict) -> dict:
        url = f"http://127.0.0.1:{self.server.port}/api/mount/{action}"
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.token}"},
        )
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 200)
            return json.loads(resp.read().decode("utf-8"))

    def test_real_core_telemetry_and_commands(self):
        # 1. Telemetry from real BridgeCore
        url = f"http://127.0.0.1:{self.server.port}/api/telemetry"
        with urllib.request.urlopen(urllib.request.Request(url)) as resp:
            telem = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(telem["connected"])
        self.assertTrue(telem["simulated"])
        self.assertIn("az_deg", telem)
        self.assertIn("focus_pos", telem)

        # 2. Safe Alt/Az GoTo (night-safe Az=180, Alt=45; check solar_confirmed only if close)
        goto_res = self._post("goto", {"name": "Deneb Test", "az": 180.0, "alt": 45.0, "solar_confirmed": True})
        self.assertTrue(goto_res["success"])

        # 3. Focus command
        foc_res = self._post("focus", {"steps": 25})
        self.assertTrue(foc_res["success"])
        self.core.wait_focus_settled(25, timeout=2.0)
        self.assertEqual(self.link.latest_telemetry.foc_steps, 25)

        # 4. Jog + Tracking + Park + Home + Stop
        self.assertTrue(self._post("jog", {"axis": "az", "dir": 1, "deg": 0.5})["success"])
        self.assertTrue(self._post("tracking", {"enabled": True, "rate": "Lunar"})["success"])
        self.assertEqual(self.core.tracking_rate, "Lunar")
        self.assertTrue(self._post("home", {"axis": "alt"})["success"])
        self.assertTrue(self._post("park", {})["success"])
        self.assertTrue(self._post("stop", {})["success"])


if __name__ == "__main__":
    unittest.main()
