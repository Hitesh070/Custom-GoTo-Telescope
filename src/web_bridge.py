"""
Web Bridge HTTP Server for Custom GoTo Telescope Mount.

Serves REST API and live telemetry streams to the Next.js / Vercel web client.
Runs in a background daemon thread with zero external dependencies (Python standard library http.server).
"""

from __future__ import annotations

import hmac
import json
import logging
import math
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse

logger = logging.getLogger("CustomGoTo.WebBridge")

MAX_REQUEST_BODY_BYTES = 65536  # 64 KiB cap to prevent memory exhaustion DoS


def _extract_telemetry_snapshot(core: Any) -> Dict[str, Any]:
    """Builds a normalized telemetry dictionary from either BridgeCore or a test mock."""
    link = getattr(core, "link", None)
    link_open = bool(link and getattr(link, "is_open", False))
    telem = getattr(link, "latest_telemetry", None) if link else None
    is_sim = bool(getattr(link, "is_simulated", False)) or type(link).__name__ == "SimLink"

    # Real BridgeCore uses methods get_telescope_altaz / get_telescope_radec_j2000 / get_cable_wrap;
    # fall back gracefully for lightweight test mocks.
    if callable(getattr(core, "get_telescope_altaz", None)):
        mount_alt, mount_az = core.get_telescope_altaz()
    else:
        mount_az = float(getattr(core, "mount_az", 0.0))
        mount_alt = float(getattr(core, "mount_alt", 0.0))

    if callable(getattr(core, "get_telescope_radec_j2000", None)):
        ra_deg, dec_deg = core.get_telescope_radec_j2000()
        ra_hours = ra_deg / 15.0
    else:
        ra_hours = float(getattr(core, "mount_ra", 0.0)) / 15.0 if hasattr(core, "mount_ra") else 0.0
        dec_deg = float(getattr(core, "mount_dec", 0.0))

    if callable(getattr(core, "get_cable_wrap", None)):
        _wrap_deg, turns = core.get_cable_wrap()
    else:
        turns = float(getattr(core, "cable_wrap_turns", 0.0))

    cable_status = "OK"
    if abs(turns) >= 1.0:
        cable_status = "STRAIN"
    elif abs(turns) >= 0.75:
        cable_status = "CAUTION"

    is_tracking = bool(
        getattr(core, "tracking_enabled", getattr(core, "is_tracking", False))
    )
    is_parked = bool(getattr(core, "is_parked", False))
    is_slewing = bool(
        getattr(core, "is_slewing", False) or (telem is not None and getattr(telem, "moving", 0) == 1)
    )

    if is_slewing:
        slew_state = "SLEWING"
    elif is_tracking:
        slew_state = "TRACKING"
    elif is_parked:
        slew_state = "PARKED"
    else:
        slew_state = "IDLE"

    tracking_rate = getattr(core, "tracking_rate", getattr(core, "tracking_rate_name", "Sidereal"))

    if telem is not None and getattr(telem, "valid", False):
        focus_pos = int(getattr(telem, "foc_steps", 0))
    else:
        focus_pos = int(getattr(core, "focus_pos", 0))

    target_az = getattr(core, "target_az", None)
    target_alt = getattr(core, "target_alt", None)

    sun_sep = getattr(core, "last_sun_distance_deg", None)
    if sun_sep is None:
        try:
            from telescope_bridge import separation_deg, sun_radec  # local import avoids cycles

            t_now = core.get_time() if callable(getattr(core, "get_time", None)) else None
            if t_now is not None and callable(getattr(core, "get_telescope_radec", None)):
                m_ra, m_dec = core.get_telescope_radec()
                s_ra, s_dec = sun_radec(t_now)
                sun_sep = round(separation_deg(m_ra, m_dec, s_ra, s_dec), 1)
            else:
                sun_sep = 99.0
        except Exception:
            sun_sep = 99.0

    return {
        "connected": link_open,
        "simulated": is_sim,
        "slew_state": slew_state,
        "tracking": is_tracking,
        "tracking_rate": tracking_rate,
        "az_deg": round(float(mount_az), 4),
        "alt_deg": round(float(mount_alt), 4),
        "ra_j2000_hours": round(float(ra_hours), 5),
        "dec_j2000_deg": round(float(dec_deg), 4),
        "target_name": getattr(core, "target_name", "None") or "None",
        "target_type": getattr(core, "target_type", "Target") or "Target",
        "target_az_deg": target_az,
        "target_alt_deg": target_alt,
        "sun_sep_deg": float(sun_sep),
        "solar_filter_confirmed": bool(getattr(core, "solar_filter_confirmed", False)),
        "cable_turns": round(float(turns), 3),
        "cable_status": cable_status,
        "focus_pos": focus_pos,
        "data_rate_hz": 25,
    }


def _map_jog_args(axis: str, dir_sign: int, deg: float) -> Tuple[str, str]:
    """Maps web D-Pad (axis, dir_sign, deg) parameters onto BridgeCore.jog(direction, speed_mode)."""
    axis_l = axis.lower().strip()
    if axis_l == "az":
        direction = "right" if dir_sign > 0 else "left"
    elif axis_l == "alt":
        direction = "up" if dir_sign > 0 else "down"
    else:
        direction = axis_l

    deg_abs = abs(deg)
    if deg_abs <= 0.15:
        speed_mode = "fine"
    elif deg_abs >= 1.5:
        speed_mode = "coarse"
    else:
        speed_mode = "medium"
    return direction, speed_mode


class TelescopeWebHandler(BaseHTTPRequestHandler):
    """HTTP Request Handler for Vercel / Mobile Web App integration."""

    core: Any = None
    auth_token: str = ""
    cors_origin: str = "*"

    def _send_json(self, status_code: int, payload: Dict[str, Any]) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Access-Control-Allow-Origin", self.cors_origin or "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_OPTIONS(self) -> None:
        """Handle CORS pre-flight requests."""
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", self.cors_origin or "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Access-Control-Max-Age", "600")
        self.end_headers()

    def _is_authorized(self) -> bool:
        expected = self.auth_token or ""
        if not expected:
            return True
        auth_header = self.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            return False
        provided = auth_header[7:].strip()
        return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))

    def do_GET(self) -> None:
        parsed_url = urlparse(self.path)

        if parsed_url.path in ("/api/telemetry", "/"):
            core = self.core
            if not core:
                self._send_json(503, {"error": "Bridge core not attached"})
                return
            self._send_json(200, _extract_telemetry_snapshot(core))
        else:
            self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        parsed_url = urlparse(self.path)

        # Validate Content-Length before allocating memory
        raw_len = self.headers.get("Content-Length", "0")
        try:
            content_length = int(raw_len)
        except ValueError:
            self._send_json(400, {"success": False, "message": "Invalid Content-Length header"})
            return

        if content_length < 0:
            self._send_json(400, {"success": False, "message": "Negative Content-Length header"})
            return
        if content_length > MAX_REQUEST_BODY_BYTES:
            self._send_json(413, {"success": False, "message": "Request payload too large"})
            return

        body = self.rfile.read(content_length).decode("utf-8", errors="replace") if content_length > 0 else "{}"

        if not self._is_authorized():
            self._send_json(401, {"success": False, "message": "Unauthorized"})
            return

        try:
            params = json.loads(body) if body.strip() else {}
            if not isinstance(params, dict):
                self._send_json(400, {"success": False, "message": "JSON object payload expected"})
                return
        except json.JSONDecodeError:
            self._send_json(400, {"success": False, "message": "Malformed JSON payload"})
            return

        core = self.core
        if not core:
            self._send_json(503, {"success": False, "message": "Bridge core not attached"})
            return

        action = parsed_url.path.replace("/api/mount/", "").strip("/")

        try:
            resp = self._dispatch_action(core, action, params)
            self._send_json(200, resp)
        except (ValueError, TypeError) as exc:
            self._send_json(400, {"success": False, "message": f"Invalid parameter: {exc}"})
        except Exception as exc:
            logger.exception("Error processing web command %s", action)
            self._send_json(500, {"success": False, "message": str(exc)})

    def _dispatch_action(self, core: Any, action: str, params: Dict[str, Any]) -> Dict[str, Any]:
        if action == "stop":
            core.emergency_stop()
            return {"success": True, "message": "Emergency Stop executed"}

        if action == "goto":
            default_alt, default_az = (
                core.get_telescope_altaz()
                if callable(getattr(core, "get_telescope_altaz", None))
                else (float(getattr(core, "mount_alt", 0.0)), float(getattr(core, "mount_az", 0.0)))
            )
            az = float(params.get("az", default_az))
            alt = float(params.get("alt", default_alt))
            if not (math.isfinite(az) and math.isfinite(alt)):
                raise ValueError("az and alt must be finite numbers")
            name = str(params.get("name", "Web Target"))[:80]
            solar_ok = bool(params.get("solar_confirmed", False))
            if callable(getattr(core, "slew_to_altaz", None)):
                res = (
                    core.slew_to_altaz(az, alt, target_name=name, solar_confirmed=True)
                    if solar_ok
                    else core.slew_to_altaz(az, alt, target_name=name)
                )
                if isinstance(res, tuple):
                    success, msg = res
                else:
                    success, msg = bool(res), f"Slewing to {name}"
                return {"success": bool(success), "message": str(msg)}
            return {"success": False, "message": f"Target core cannot slew to Alt/Az ({az}, {alt})"}

        if action == "jog":
            axis = str(params.get("axis", "az")).lower()
            dir_sign = 1 if int(params.get("dir", 1)) >= 0 else -1
            deg = float(params.get("deg", 0.5))
            if callable(getattr(core, "jog_axis", None)):
                success = bool(core.jog_axis(axis, dir_sign, deg))
                return {"success": success, "message": f"Jogged {axis.upper()} {dir_sign * deg}°"}
            if callable(getattr(core, "jog", None)):
                direction, speed_mode = _map_jog_args(axis, dir_sign, deg)
                core.jog(direction, speed_mode)
                return {"success": True, "message": f"Jogged {axis.upper()} ({direction}, {speed_mode})"}
            return {"success": False, "message": "Jog operation not supported by core"}

        if action == "tracking":
            cur_tracking = bool(getattr(core, "tracking_enabled", getattr(core, "is_tracking", False)))
            enable = bool(params.get("enabled", not cur_tracking))
            rate = params.get("rate")
            if rate and callable(getattr(core, "set_tracking_rate", None)):
                core.set_tracking_rate(str(rate))
            if callable(getattr(core, "set_tracking", None)):
                core.set_tracking(enable)
            else:
                core.tracking_enabled = enable
                if enable and callable(getattr(core, "update_tracking", None)):
                    core.update_tracking()
            return {"success": True, "message": f"Tracking set to {enable}"}

        if action == "unwind":
            if callable(getattr(core, "unwind_cable", None)):
                res = core.unwind_cable()
                ok = True if res is None else bool(res)
                return {"success": ok, "message": "Unwinding cable initiated" if ok else "Unwind refused"}
            return {"success": False, "message": "Unwind not supported"}

        if action in ("focus", "focuser"):
            if params.get("zero") is True and callable(getattr(core, "zero_focus", None)):
                ok = bool(core.zero_focus())
                return {"success": ok, "message": "Focus position zeroed (0 steps)"}
            steps = int(params.get("steps", 0))
            if "dir" in params and int(params["dir"]) < 0:
                steps = -abs(steps)
            if callable(getattr(core, "move_focus_steps", None)):
                ok = bool(core.move_focus_steps(steps))
                return {"success": ok, "message": f"Focus moved by {steps:+d} steps" if ok else "Focus move rejected"}
            if callable(getattr(core, "move_focus", None)):
                core.move_focus(steps)
                return {"success": True, "message": f"Focus moved by {steps:+d} steps"}
            return {"success": False, "message": "Focus control not supported"}

        if action == "home":
            axis = str(params.get("axis", "alt")).upper()
            if axis not in ("AZ", "ALT"):
                raise ValueError("home axis must be 'az' or 'alt'")
            if callable(getattr(core, "home_axis", None)):
                core.home_axis(axis)
                return {"success": True, "message": f"Homing {axis} axis initiated"}
            return {"success": False, "message": "Homing not supported"}

        if action == "park":
            if callable(getattr(core, "park", None)):
                core.park()
                return {"success": True, "message": "Mount parked"}
            if callable(getattr(core, "park_mount", None)):
                core.park_mount()
                return {"success": True, "message": "Mount parked"}
            return {"success": False, "message": "Park not supported"}

        if action == "sync":
            if callable(getattr(core, "sync", None)):
                core.sync()
                return {"success": True, "message": "Target synced"}
            if callable(getattr(core, "sync_to_target", None)):
                core.sync_to_target()
                return {"success": True, "message": "Target synced"}
            return {"success": False, "message": "Sync not supported"}

        return {"success": False, "message": f"Unknown action: {action}"}

    def log_message(self, format: str, *args: Any) -> None:
        """Silence standard console spam."""


class WebBridgeServer:
    """Manages background HTTP server for Web and Vercel clients."""

    def __init__(
        self,
        core: Any,
        host: str = "127.0.0.1",
        port: int = 8080,
        auth_token: str = "",
        cors_origin: str = "*",
    ):
        self.core = core
        self.host = host
        self.port = port
        self.auth_token = auth_token
        self.cors_origin = cors_origin
        self.server: Optional[ThreadingHTTPServer] = None
        self.thread: Optional[threading.Thread] = None

    def start(self) -> None:
        TelescopeWebHandler.core = self.core
        TelescopeWebHandler.auth_token = self.auth_token
        TelescopeWebHandler.cors_origin = self.cors_origin

        if self.host in ("0.0.0.0", "::") and not self.auth_token:
            logger.warning(
                "WebBridgeServer bound to %s without web_server_token configured; "
                "set web_server_token in telescope_config.json to require Bearer auth.",
                self.host,
            )

        ports_to_try = list(dict.fromkeys([self.port, 8088, 8000, 8888]))
        started = False
        for p in ports_to_try:
            try:
                self.server = ThreadingHTTPServer((self.host, p), TelescopeWebHandler)
                self.server.daemon_threads = True
                self.port = p
                self.thread = threading.Thread(target=self.server.serve_forever, daemon=True, name="WebBridgeHTTP")
                self.thread.start()
                logger.info("Custom GoTo Web Bridge HTTP server started on http://%s:%d", self.host, self.port)
                started = True
                break
            except Exception as e:
                logger.debug("Port %d unavailable (%s), trying fallback...", p, e)

        if not started:
            logger.error("Failed to bind Web Bridge server on any port in %s", ports_to_try)

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
            logger.info("Web Bridge HTTP server stopped")
