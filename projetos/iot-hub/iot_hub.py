#!/usr/bin/env python3
"""
Central IoT (iot-hub) — Gateway Local Genérico para Dispositivos Inteligentes
Porta padrão: 1889 (ou via IOT_HUB_PORT)
Drivers suportados:
  - tuya_local : Comunicação direta via LAN (TCP 6668 + descoberta UDP 6666/6667)
  - wol        : Wake-on-LAN (Magic Packet UDP para ligar PCs/servidores na rede)
  - http       : Dispositivos/Webhooks HTTP genéricos (Shelly, Tasmota, ESPHome, Node-RED)
Hardware alvo: TV Box Allwinner H313 ARM64, 1 GB DDR3 RAM.
"""

import hashlib
import hmac
import json
import os
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

try:
    import tinytuya
    HAS_TINYTUYA = True
except Exception:
    tinytuya = None
    HAS_TINYTUYA = False

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("IOT_HUB_PORT", "1889"))
DATA_PATH = os.environ.get("IOT_HUB_DATA", "/etc/iot-hub/devices.json")
MONITOR_TUYA_PATH = os.environ.get("MONITOR_TUYA_PATH", "/etc/tvbox-monitor/tuya.json")

DEFAULT_STORE = {
    "devices": [],
    "providers": {
        "tuya_cloud": {
            "baseUrl": "https://openapi.tuyaus.com",
            "homeId": "",
            "accessId": "",
            "accessSecret": "",
        }
    },
}


class Store:
    """Armazenamento JSON thread-safe com permissão 0600."""

    def __init__(self, path):
        self.path = path
        self._lock = threading.RLock()

    def load(self):
        with self._lock:
            if not os.path.isfile(self.path):
                return json.loads(json.dumps(DEFAULT_STORE))
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    return json.loads(json.dumps(DEFAULT_STORE))
                data.setdefault("devices", [])
                data.setdefault("providers", {})
                data["providers"].setdefault(
                    "tuya_cloud",
                    {
                        "baseUrl": "https://openapi.tuyaus.com",
                        "homeId": "",
                        "accessId": "",
                        "accessSecret": "",
                    },
                )
                return data
            except Exception as exc:
                print(f"[Store] Erro ao ler {self.path}: {exc}")
                return json.loads(json.dumps(DEFAULT_STORE))

    def save(self, data):
        with self._lock:
            parent = os.path.dirname(self.path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
                f.write("\n")
            os.replace(tmp, self.path)
            try:
                os.chmod(self.path, 0o600)
            except Exception:
                pass
            return data

    def get_device(self, dev_id):
        data = self.load()
        for dev in data["devices"]:
            if dev.get("id") == dev_id:
                return dev
        return None

    def upsert_device(self, dev_obj):
        with self._lock:
            data = self.load()
            dev_id = str(dev_obj.get("id", "")).strip()
            if not dev_id:
                raise ValueError("Campo 'id' é obrigatório")
            dev_obj["id"] = dev_id
            found = False
            for idx, existing in enumerate(data["devices"]):
                if existing.get("id") == dev_id:
                    merged = dict(existing)
                    merged_cfg = dict(existing.get("config") or {})
                    new_cfg = dev_obj.get("config") or {}
                    # Preserva localKey existente se o frontend enviar mascarado/vazio
                    if (
                        "localKey" in new_cfg
                        and (not new_cfg["localKey"] or new_cfg["localKey"] == "***")
                        and merged_cfg.get("localKey")
                    ):
                        new_cfg = dict(new_cfg)
                        new_cfg["localKey"] = merged_cfg["localKey"]
                    merged_cfg.update(new_cfg)
                    merged.update({k: v for k, v in dev_obj.items() if k != "config"})
                    merged["config"] = merged_cfg
                    data["devices"][idx] = merged
                    dev_obj = merged
                    found = True
                    break
            if not found:
                dev_obj.setdefault("name", dev_id)
                dev_obj.setdefault("room", "Geral")
                dev_obj.setdefault("type", "plug")
                dev_obj.setdefault("driver", "tuya_local")
                dev_obj.setdefault("enabled", True)
                dev_obj.setdefault("config", {})
                data["devices"].append(dev_obj)
            self.save(data)
            return dev_obj

    def delete_device(self, dev_id):
        with self._lock:
            data = self.load()
            before = len(data["devices"])
            data["devices"] = [d for d in data["devices"] if d.get("id") != dev_id]
            if len(data["devices"]) == before:
                return False
            self.save(data)
            return True


store = Store(DATA_PATH)


def get_effective_tuya_cloud_creds():
    """Obtém credenciais da Tuya Cloud (do próprio iot-hub ou herdadas do tvbox-monitor)."""
    data = store.load()
    cfg = dict(data.get("providers", {}).get("tuya_cloud") or {})
    if cfg.get("accessId") and cfg.get("accessSecret"):
        return cfg, "iot-hub"
    if os.path.isfile(MONITOR_TUYA_PATH):
        try:
            with open(MONITOR_TUYA_PATH, "r", encoding="utf-8") as f:
                m = json.load(f)
            if m.get("accessId") and m.get("accessSecret"):
                return {
                    "baseUrl": m.get("baseUrl", "https://openapi.tuyaus.com"),
                    "homeId": str(m.get("homeId", "") or ""),
                    "accessId": str(m.get("accessId", "")),
                    "accessSecret": str(m.get("accessSecret", "")),
                }, "tvbox-monitor"
        except Exception:
            pass
    return cfg, "none"


def tuya_cloud_request(cfg, method, path, body=None, token=""):
    base_url = str(cfg.get("baseUrl", "https://openapi.tuyaus.com")).rstrip("/")
    access_id = str(cfg.get("accessId", "")).strip()
    access_secret = str(cfg.get("accessSecret", "")).strip()
    body_str = json.dumps(body) if body is not None else ""
    t = str(int(time.time() * 1000))
    content_hash = hashlib.sha256(body_str.encode("utf-8")).hexdigest()
    string_to_sign = "\n".join([method.upper(), content_hash, "", path])
    sign_str = access_id + token + t + string_to_sign
    sign = hmac.new(
        access_secret.encode("utf-8"),
        sign_str.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest().upper()
    headers = {
        "client_id": access_id,
        "sign": sign,
        "t": t,
        "sign_method": "HMAC-SHA256",
        "Content-Type": "application/json",
    }
    if token:
        headers["access_token"] = token
    req = urllib.request.Request(
        base_url + path,
        data=body_str.encode("utf-8") if body is not None else None,
        headers=headers,
        method=method.upper(),
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def sync_from_tuya_cloud():
    """Importa dispositivos e local_key da Tuya Cloud para armazenamento 100% local."""
    cfg, source = get_effective_tuya_cloud_creds()
    if not cfg.get("accessId") or not cfg.get("accessSecret"):
        raise RuntimeError("Credenciais Tuya Cloud não configuradas.")
    tok_res = tuya_cloud_request(cfg, "GET", "/v1.0/token?grant_type=1")
    if not tok_res.get("success"):
        raise RuntimeError(tok_res.get("msg") or "Falha ao autenticar na Tuya Cloud")
    token = tok_res["result"]["access_token"]

    home_id = str(cfg.get("homeId", "") or "").strip()
    raw_devices = []
    if home_id:
        res = tuya_cloud_request(cfg, "GET", f"/v1.0/homes/{home_id}/devices", token=token)
        if not res.get("success"):
            raise RuntimeError(res.get("msg") or "Falha ao listar dispositivos da casa na Tuya Cloud")
        raw_devices = res.get("result") or []
    else:
        res = tuya_cloud_request(cfg, "GET", "/v1.0/iot-01/associated-users/devices?last_row_key=&size=50", token=token)
        if not res.get("success"):
            raise RuntimeError(res.get("msg") or "Falha ao listar dispositivos na Tuya Cloud")
        raw_devices = (res.get("result") or {}).get("devices") or []

    imported = []
    lan_map = lan_scanner.get_discovered_by_id()

    for item in raw_devices:
        dev_id = str(item.get("id", "")).strip()
        if not dev_id:
            continue
        local_key = str(item.get("local_key", "") or "").strip()
        # Se a listagem da casa não trouxer local_key, consulta o detalhe do device
        if not local_key:
            try:
                det = tuya_cloud_request(cfg, "GET", f"/v1.0/devices/{dev_id}", token=token)
                if det.get("success") and isinstance(det.get("result"), dict):
                    local_key = str(det["result"].get("local_key", "") or "").strip()
            except Exception:
                pass

        lan_info = lan_map.get(dev_id) or {}
        existing = store.get_device(dev_id) or {}
        existing_cfg = existing.get("config") or {}

        ip = lan_info.get("ip") or existing_cfg.get("ip") or ""
        version = str(lan_info.get("version") or existing_cfg.get("version") or "3.4")

        category = str(item.get("category", "") or "")
        dev_type = "plug"
        if category in ("dj", "dd", "fwd", "dc", "xdd"):
            dev_type = "light"
        elif category in ("kg", "tdq"):
            dev_type = "switch"

        dev_obj = {
            "id": dev_id,
            "name": existing.get("name") or item.get("name") or dev_id,
            "room": existing.get("room") or "Geral",
            "type": existing.get("type") or dev_type,
            "driver": "tuya_local",
            "enabled": existing.get("enabled", True),
            "config": {
                "ip": ip,
                "localKey": local_key or existing_cfg.get("localKey", ""),
                "version": version,
                "productKey": item.get("product_id") or lan_info.get("productKey") or "",
                "category": category,
                "switchDp": existing_cfg.get("switchDp", "1"),
                "countdownDp": existing_cfg.get("countdownDp", "9"),
                "powerDp": existing_cfg.get("powerDp", "19"),
                "voltageDp": existing_cfg.get("voltageDp", "20"),
                "currentDp": existing_cfg.get("currentDp", "18"),
                "kwhDp": existing_cfg.get("kwhDp", "17"),
            },
        }
        store.upsert_device(dev_obj)
        imported.append(
            {
                "id": dev_id,
                "name": dev_obj["name"],
                "ip": ip,
                "version": version,
                "hasLocalKey": bool(dev_obj["config"]["localKey"]),
            }
        )

    return {"source": source, "count": len(imported), "devices": imported}


class TuyaLanScanner:
    """Descobre dispositivos Tuya na LAN (UDP 6666/6667) e atualiza IPs automaticamente."""

    def __init__(self):
        self._lock = threading.Lock()
        self._discovered = {}  # dev_id -> {id, ip, version, productKey, lastSeen}
        self._last_scan = 0.0

    def scan(self, wait_sec=4.0):
        if not HAS_TINYTUYA:
            return []
        try:
            raw = tinytuya.deviceScan(verbose=False, maxretry=max(1, int(wait_sec / 2)), color=False, poll=False)
        except Exception as exc:
            print(f"[Scanner] Erro no scan LAN: {exc}")
            raw = {}

        now = int(time.time())
        updated_ips = 0
        with self._lock:
            self._last_scan = now
            for ip, info in (raw or {}).items():
                if not isinstance(info, dict):
                    continue
                dev_id = str(info.get("gwId") or info.get("id") or "").strip()
                if not dev_id:
                    continue
                ver = str(info.get("version") or "3.3")
                rec = {
                    "id": dev_id,
                    "ip": str(info.get("ip") or ip),
                    "version": ver,
                    "productKey": str(info.get("productKey") or ""),
                    "lastSeen": now,
                }
                self._discovered[dev_id] = rec

                # Atualiza IP/versão automaticamente no cadastro se o device já existir
                existing = store.get_device(dev_id)
                if existing and existing.get("driver") == "tuya_local":
                    cfg = existing.get("config") or {}
                    if cfg.get("ip") != rec["ip"] or str(cfg.get("version", "")) != ver:
                        store.upsert_device(
                            {
                                "id": dev_id,
                                "config": {"ip": rec["ip"], "version": ver},
                            }
                        )
                        updated_ips += 1

        if updated_ips:
            print(f"[Scanner] {updated_ips} dispositivo(s) tiveram IP/versão atualizados via LAN.")
        return self.get_discovered_list()

    def get_discovered_list(self):
        with self._lock:
            return list(self._discovered.values())

    def get_discovered_by_id(self):
        with self._lock:
            return dict(self._discovered)

    def start_background_loop(self):
        def _loop():
            # Scan inicial logo ao subir
            time.sleep(1.5)
            while True:
                try:
                    self.scan(wait_sec=4.0)
                except Exception as exc:
                    print(f"[Scanner] Loop erro: {exc}")
                time.sleep(180)  # Revalida IPs DHCP a cada 3 minutos

        t = threading.Thread(target=_loop, daemon=True, name="tuya-lan-scanner")
        t.start()


lan_scanner = TuyaLanScanner()


class DeviceManager:
    """Gerencia comunicação por driver com trava por dispositivo e cache curto."""

    def __init__(self):
        self._locks = {}
        self._locks_guard = threading.Lock()
        self._cache = {}  # dev_id -> (timestamp, status_dict)
        self._cache_ttl = 3.0

    def _dev_lock(self, dev_id):
        with self._locks_guard:
            if dev_id not in self._locks:
                self._locks[dev_id] = threading.Lock()
            return self._locks[dev_id]

    def invalidate(self, dev_id):
        self._cache.pop(dev_id, None)

    def get_status(self, dev, force=False):
        dev_id = dev["id"]
        now = time.time()
        if not force and dev_id in self._cache:
            ts, cached = self._cache[dev_id]
            if (now - ts) < self._cache_ttl:
                return cached

        driver = dev.get("driver", "tuya_local")
        lock = self._dev_lock(dev_id)
        with lock:
            if not force and dev_id in self._cache:
                ts, cached = self._cache[dev_id]
                if (now - ts) < self._cache_ttl:
                    return cached
            try:
                if driver == "tuya_local":
                    st = self._tuya_local_status(dev)
                elif driver == "wol":
                    st = self._wol_status(dev)
                elif driver == "http":
                    st = self._http_status(dev)
                else:
                    st = {"online": False, "error": f"Driver desconhecido: {driver}"}
            except Exception as exc:
                st = {"online": False, "error": str(exc)}

            st["updatedAt"] = int(time.time())
            self._cache[dev_id] = (time.time(), st)
            return st

    def send_action(self, dev, payload):
        dev_id = dev["id"]
        driver = dev.get("driver", "tuya_local")
        lock = self._dev_lock(dev_id)
        with lock:
            if driver == "tuya_local":
                res = self._tuya_local_set(dev, payload)
            elif driver == "wol":
                res = self._wol_wake(dev)
            elif driver == "http":
                res = self._http_set(dev, payload)
            else:
                raise RuntimeError(f"Driver não suportado: {driver}")
            self.invalidate(dev_id)
            return res

    # ---------- Driver: tuya_local ----------
    def _build_tuya_device(self, dev):
        if not HAS_TINYTUYA:
            raise RuntimeError("Biblioteca tinytuya não instalada no ambiente.")
        cfg = dev.get("config") or {}
        ip = str(cfg.get("ip", "") or "").strip()
        local_key = str(cfg.get("localKey", "") or "").strip()
        if not ip:
            # Tenta buscar do último scan LAN
            lan = lan_scanner.get_discovered_by_id().get(dev["id"])
            if lan and lan.get("ip"):
                ip = lan["ip"]
        if not ip:
            raise RuntimeError("IP do dispositivo ainda não descoberto na LAN.")
        if not local_key:
            raise RuntimeError("local_key não configurada (importe da Tuya Cloud ou preencha manualmente).")

        ver_raw = str(cfg.get("version", "3.4") or "3.4").strip()
        try:
            ver = float(ver_raw)
        except ValueError:
            ver = 3.4

        d = tinytuya.OutletDevice(dev["id"], ip, local_key)
        d.set_version(ver)
        d.set_socketTimeout(3.5)
        d.set_socketRetryLimit(1)
        return d, cfg

    def _tuya_local_status(self, dev):
        d, cfg = self._build_tuya_device(dev)
        try:
            # updatedps() pede à tomada para atualizar leituras de energia (Watts/Volts/mA) antes de responder
            raw = d.status()
            if not isinstance(raw, dict) or "Error" in raw:
                err_msg = raw.get("Error") if isinstance(raw, dict) else "Sem resposta local"
                raise RuntimeError(str(err_msg))
            dps = raw.get("dps") or {}
            if not isinstance(dps, dict):
                dps = {}

            sw_dp = str(cfg.get("switchDp", "1") or "1")
            cd_dp = str(cfg.get("countdownDp", "9") or "9")
            pw_dp = str(cfg.get("powerDp", "19") or "19")
            vl_dp = str(cfg.get("voltageDp", "20") or "20")
            cu_dp = str(cfg.get("currentDp", "18") or "18")
            kw_dp = str(cfg.get("kwhDp", "17") or "17")

            is_on = bool(dps.get(sw_dp, False))
            has_watt = pw_dp in dps
            power_w = round(float(dps.get(pw_dp, 0)) / 10.0, 1) if has_watt else 0.0
            voltage_v = round(float(dps.get(vl_dp, 0)) / 10.0, 1) if vl_dp in dps else 0.0
            current_ma = int(dps.get(cu_dp, 0)) if cu_dp in dps else 0
            kwh_total = round(float(dps.get(kw_dp, 0)) / 100.0, 2) if kw_dp in dps else 0.0
            countdown_sec = int(dps.get(cd_dp, 0)) if cd_dp in dps else 0

            return {
                "online": True,
                "mode": "local",
                "isOn": is_on,
                "hasWattmeter": has_watt,
                "powerW": power_w,
                "voltageV": voltage_v,
                "currentMa": current_ma,
                "kwhTotal": kwh_total,
                "countdownSec": countdown_sec,
                "rawDps": dps,
            }
        finally:
            try:
                d.close()
            except Exception:
                pass

    def _tuya_local_set(self, dev, payload):
        d, cfg = self._build_tuya_device(dev)
        sw_dp = str(cfg.get("switchDp", "1") or "1")
        cd_dp = str(cfg.get("countdownDp", "9") or "9")

        dps_to_send = {}
        # Formato genérico: {"power": true, "countdown": 90}
        if "power" in payload:
            dps_to_send[sw_dp] = bool(payload["power"])
        if "switch_1" in payload:
            dps_to_send[sw_dp] = bool(payload["switch_1"])
        if "switch" in payload:
            dps_to_send[sw_dp] = bool(payload["switch"])
        if "countdown" in payload:
            dps_to_send[cd_dp] = max(0, int(payload["countdown"]))
        if "countdown_1" in payload:
            dps_to_send[cd_dp] = max(0, int(payload["countdown_1"]))

        # Formato compatível com Tuya Cloud commands: [{"code": "switch_1", "value": true}]
        if isinstance(payload.get("commands"), list):
            for cmd in payload["commands"]:
                if not isinstance(cmd, dict):
                    continue
                code = str(cmd.get("code", "")).strip()
                val = cmd.get("value")
                if code in ("switch_1", "switch"):
                    dps_to_send[sw_dp] = bool(val)
                elif code in ("countdown_1", "countdown"):
                    dps_to_send[cd_dp] = max(0, int(val))
                elif code.isdigit():
                    dps_to_send[code] = val

        # Formato avançado direto: {"dps": {"1": true}}
        if isinstance(payload.get("dps"), dict):
            for k, v in payload["dps"].items():
                dps_to_send[str(k)] = v

        if not dps_to_send:
            raise ValueError("Nenhum comando válido enviado (use power, countdown, commands ou dps).")

        try:
            res = d.set_multiple_values(dps_to_send)
            if isinstance(res, dict) and "Error" in res:
                raise RuntimeError(str(res["Error"]))
            return {"ok": True, "sentDps": dps_to_send, "raw": res}
        finally:
            try:
                d.close()
            except Exception:
                pass

    # ---------- Driver: wol (Wake-on-LAN) ----------
    def _wol_status(self, dev):
        cfg = dev.get("config") or {}
        ip = str(cfg.get("ip", "") or "").strip()
        if not ip:
            return {"online": True, "isOn": False, "mode": "wol"}
        try:
            proc = subprocess.run(
                ["ping", "-c", "1", "-W", "1", ip],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2,
            )
            alive = proc.returncode == 0
            return {"online": True, "isOn": alive, "mode": "wol"}
        except Exception:
            return {"online": True, "isOn": False, "mode": "wol"}

    def _wol_wake(self, dev):
        cfg = dev.get("config") or {}
        mac = str(cfg.get("mac", "") or "").strip()
        clean = re.sub(r"[^0-9a-fA-F]", "", mac)
        if len(clean) != 12:
            raise ValueError("MAC address inválido para Wake-on-LAN.")
        packet = bytes.fromhex("FF" * 6 + clean * 16)
        bcast = str(cfg.get("broadcast", "255.255.255.255") or "255.255.255.255")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            s.sendto(packet, (bcast, 9))
        return {"ok": True, "action": "wol_sent", "mac": mac}

    # ---------- Driver: http (Webhook / Shelly / Tasmota / ESPHome) ----------
    def _http_status(self, dev):
        cfg = dev.get("config") or {}
        url = str(cfg.get("statusUrl", "") or "").strip()
        if not url:
            return {"online": True, "isOn": False, "mode": "http"}
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=4) as resp:
            body = resp.read().decode("utf-8", errors="ignore")
        try:
            parsed = json.loads(body)
            is_on = bool(
                parsed.get("isOn")
                if "isOn" in parsed
                else parsed.get("ison", parsed.get("power", parsed.get("state") in ("ON", True, 1)))
            )
            return {"online": True, "isOn": is_on, "mode": "http", "raw": parsed}
        except Exception:
            is_on = "ON" in body.upper() or "TRUE" in body.upper()
            return {"online": True, "isOn": is_on, "mode": "http"}

    def _http_set(self, dev, payload):
        cfg = dev.get("config") or {}
        want_on = bool(payload.get("power", payload.get("switch_1", True)))
        url = str(cfg.get("onUrl" if want_on else "offUrl", "") or "").strip()
        if not url:
            raise ValueError("URL de acionamento (onUrl/offUrl) não configurada.")
        method = str(cfg.get("method", "GET") or "GET").upper()
        req = urllib.request.Request(url, method=method)
        with urllib.request.urlopen(req, timeout=5) as resp:
            txt = resp.read().decode("utf-8", errors="ignore")
        return {"ok": True, "status": resp.status, "body": txt[:200]}


manager = DeviceManager()


def sanitize_device_for_api(dev):
    """Remove segredos (localKey real) da listagem pública, mantendo indicador booleano."""
    copy = dict(dev)
    cfg = dict(dev.get("config") or {})
    has_key = bool(cfg.get("localKey"))
    if "localKey" in cfg:
        cfg["localKey"] = "***" if has_key else ""
    cfg["hasLocalKey"] = has_key
    copy["config"] = cfg
    return copy


class IoTHubHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send_json(self, code, data):
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self):
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)

        if path == "/" or path == "/index.html":
            index_path = os.path.join(BASE_DIR, "index.html")
            if os.path.isfile(index_path):
                with open(index_path, "rb") as f:
                    content = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)
                return
            self._send_json(404, {"error": "index.html não encontrado"})
            return

        if path == "/api/health":
            data = store.load()
            self._send_json(
                200,
                {
                    "ok": True,
                    "service": "iot-hub",
                    "port": PORT,
                    "tinytuya": HAS_TINYTUYA,
                    "drivers": ["tuya_local", "wol", "http"],
                    "deviceCount": len(data.get("devices", [])),
                    "discoveredCount": len(lan_scanner.get_discovered_list()),
                },
            )
            return

        if path == "/api/devices":
            refresh = qs.get("refresh", ["0"])[0] in ("1", "true", "yes")
            include_status = qs.get("status", ["1"])[0] not in ("0", "false", "no")
            data = store.load()
            result = []
            for dev in data.get("devices", []):
                item = sanitize_device_for_api(dev)
                if include_status and dev.get("enabled", True):
                    item["status"] = manager.get_status(dev, force=refresh)
                result.append(item)
            self._send_json(200, {"devices": result})
            return

        if path == "/api/discovered":
            known_ids = {d["id"] for d in store.load().get("devices", [])}
            items = []
            for rec in lan_scanner.get_discovered_list():
                entry = dict(rec)
                entry["registered"] = rec["id"] in known_ids
                items.append(entry)
            self._send_json(200, {"discovered": items})
            return

        if path == "/api/providers/tuya-cloud/config":
            cfg, source = get_effective_tuya_cloud_creds()
            self._send_json(
                200,
                {
                    "source": source,
                    "baseUrl": cfg.get("baseUrl", "https://openapi.tuyaus.com"),
                    "homeId": cfg.get("homeId", ""),
                    "accessId": cfg.get("accessId", ""),
                    "hasSecret": bool(cfg.get("accessSecret")),
                },
            )
            return

        m = re.match(r"^/api/devices/([^/]+)/status$", path)
        if m:
            dev_id = m.group(1)
            dev = store.get_device(dev_id)
            if not dev:
                self._send_json(404, {"error": "Dispositivo não encontrado"})
                return
            force = qs.get("force", ["0"])[0] in ("1", "true", "yes")
            st = manager.get_status(dev, force=force)
            self._send_json(200, {"device": sanitize_device_for_api(dev), "status": st})
            return

        m_dev = re.match(r"^/api/devices/([^/]+)$", path)
        if m_dev:
            dev = store.get_device(m_dev.group(1))
            if not dev:
                self._send_json(404, {"error": "Dispositivo não encontrado"})
                return
            self._send_json(200, {"device": sanitize_device_for_api(dev)})
            return

        self._send_json(404, {"error": "Endpoint não encontrado"})

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"

        try:
            body = self._read_json()
        except Exception as exc:
            self._send_json(400, {"error": f"JSON inválido: {exc}"})
            return

        try:
            if path == "/api/devices":
                saved = store.upsert_device(body)
                manager.invalidate(saved["id"])
                self._send_json(200, {"ok": True, "device": sanitize_device_for_api(saved)})
                return

            if path == "/api/discover":
                wait_sec = float(body.get("waitSec", 4.0) or 4.0)
                found = lan_scanner.scan(wait_sec=min(10.0, max(2.0, wait_sec)))
                self._send_json(200, {"ok": True, "discovered": found})
                return

            if path == "/api/providers/tuya-cloud/config":
                data = store.load()
                cur = dict(data["providers"].get("tuya_cloud") or {})
                for k in ("baseUrl", "homeId", "accessId"):
                    if k in body and body[k] is not None:
                        cur[k] = str(body[k]).strip()
                if body.get("accessSecret") and body["accessSecret"] != "***":
                    cur["accessSecret"] = str(body["accessSecret"]).strip()
                data["providers"]["tuya_cloud"] = cur
                store.save(data)
                self._send_json(200, {"ok": True})
                return

            if path == "/api/providers/tuya-cloud/sync":
                res = sync_from_tuya_cloud()
                self._send_json(200, {"ok": True, **res})
                return

            m = re.match(r"^/api/devices/([^/]+)/(set|commands|action)$", path)
            if m:
                dev_id = m.group(1)
                dev = store.get_device(dev_id)
                if not dev:
                    self._send_json(404, {"error": "Dispositivo não encontrado"})
                    return
                res = manager.send_action(dev, body)
                self._send_json(200, res)
                return

            self._send_json(404, {"error": "Endpoint não encontrado"})
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
        except Exception as exc:
            self._send_json(500, {"error": str(exc)})

    def do_DELETE(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        m = re.match(r"^/api/devices/([^/]+)$", path)
        if m:
            dev_id = m.group(1)
            if store.delete_device(dev_id):
                manager.invalidate(dev_id)
                self._send_json(200, {"ok": True})
            else:
                self._send_json(404, {"error": "Dispositivo não encontrado"})
            return
        self._send_json(404, {"error": "Endpoint não encontrado"})


def main():
    print(f"[Central IoT] Iniciando na porta {PORT} (tinytuya={HAS_TINYTUYA})...")
    lan_scanner.start_background_loop()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), IoTHubHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
