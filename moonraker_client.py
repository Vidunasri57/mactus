import ipaddress
import json
from pathlib import Path
import requests

DEFAULT_PORT = 7125


class MoonrakerError(Exception):
    """Raised when Moonraker configuration, network reachability, or API calls fail."""


class MoonrakerClient:
    def __init__(self, config_path: Path, port: int = DEFAULT_PORT):
        self.config_path = Path(config_path)
        self.port = port

    def load_config(self) -> dict:
        if self.config_path.exists():
            try:
                data = json.loads(self.config_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return {
                        "ip": str(data.get("ip", "")).strip(),
                        "api_key": str(data.get("api_key", "")).strip(),
                    }
            except (OSError, ValueError):
                pass
        return {"ip": "", "api_key": ""}

    def save_config(self, ip: str, api_key: str | None = None) -> dict:
        clean_ip = str(ip or "").strip()
        try:
            ipaddress.ip_address(clean_ip)
        except ValueError as exc:
            raise MoonrakerError("Enter a valid Raspberry Pi IP address.") from exc

        existing = self.load_config()
        final_key = (
            str(api_key).strip()
            if api_key is not None and str(api_key).strip() != ""
            else existing.get("api_key", "")
        )

        payload = {"ip": clean_ip, "api_key": final_key}
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.config_path.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp_path.replace(self.config_path)

        try:
            self.config_path.chmod(0o600)
        except OSError:
            pass

        return payload

    def _base_and_headers(self) -> tuple[str, dict]:
        cfg = self.load_config()
        ip = cfg.get("ip", "")
        if not ip:
            raise MoonrakerError("Raspberry Pi IP address is not configured.")
        try:
            ipaddress.ip_address(ip)
        except ValueError as exc:
            raise MoonrakerError(f"Invalid Raspberry Pi IP address: {ip}") from exc

        headers = {"X-Api-Key": cfg["api_key"]} if cfg.get("api_key") else {}
        return f"http://{ip}:{self.port}", headers

    def get_json(self, path: str, timeout: float = 3.0) -> dict:
        base, headers = self._base_and_headers()
        clean_path = path if path.startswith("/") else f"/{path}"
        try:
            resp = requests.get(f"{base}{clean_path}", headers=headers, timeout=timeout)
            resp.raise_for_status()
            return resp.json()
        except requests.RequestException as exc:
            raise MoonrakerError(str(exc)[:200]) from exc

    def post_gcode(self, script: str, timeout: float = 14400.0) -> dict:
        clean_script = str(script or "").strip()
        if not clean_script:
            raise MoonrakerError("G-code script cannot be empty.")
        base, headers = self._base_and_headers()
        try:
            resp = requests.post(
                f"{base}/printer/gcode/script",
                params={"script": clean_script},
                headers=headers,
                timeout=timeout,
            )
            resp.raise_for_status()
            return resp.json() if resp.text else {"ok": True}
        except requests.RequestException as exc:
            detail = str(exc)[:200]
            if getattr(exc, "response", None) is not None and exc.response.text:
                detail = exc.response.text[:200]
            raise MoonrakerError(detail) from exc

    def get_printer_info(self) -> dict:
        payload = self.get_json("/printer/info", timeout=2.5)
        result = payload.get("result", {}) if isinstance(payload, dict) else {}
        state_str = str(result.get("state", "Unknown"))
        return {
            "connected": True,
            "klipper_state": state_str,
            "klipper_ready": state_str.lower() == "ready",
            "hostname": result.get("hostname", ""),
            "message": result.get("state_message", "Moonraker connected"),
        }

    def query_objects(self, objects: list[str], timeout: float = 2.5) -> dict:
        query_str = "&".join(objects)
        payload = self.get_json(f"/printer/objects/query?{query_str}", timeout=timeout)
        result = payload.get("result", {}) if isinstance(payload, dict) else {}
        status = result.get("status", {}) if isinstance(result, dict) else {}
        return status if isinstance(status, dict) else {}