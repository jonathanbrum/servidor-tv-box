# 🏠 Central IoT (`iot-hub`) — Gateway Local Genérico (`:1889`)

> **Objetivo:** Centralizar a comunicação com dispositivos inteligentes da rede local (tomadas Wi-Fi Tuya/Smart Life, Wake-on-LAN, webhooks HTTP como Shelly/Tasmota/ESPHome) em uma **API REST genérica e 100% local**, eliminando a dependência da nuvem da Tuya (e o erro de expiração do *IoT Core*) e evitando conflitos de conexões TCP simultâneas entre apps da TV Box.

---

## 1. Arquitetura e Drivers
* **Serviço:** `iot-hub.service` rodando em `/opt/iot-hub/iot_hub.py` via ambiente virtual leve (`/opt/iot-hub/.venv` com `python3-cryptography` do Debian + `tinytuya`), limitado a `MemoryMax=55M`.
* **Armazenamento seguro:** `/etc/iot-hub/devices.json` (permissão `0600`), contendo o cadastro de dispositivos e suas `local_key` criptografadas.
* **Drivers incluídos:**
  * **`tuya_local`:** Comunicação direta na LAN (TCP porta `6668`, protocolos `3.1`, `3.3`, `3.4` e `3.5`) com trava por dispositivo (`threading.Lock`), cache curto de `3s` e **descoberta automática de IPs via UDP `6666`/`6667`** (atualiza o IP sozinha se o DHCP mudar).
  * **`wol`:** Envia *Magic Packet* UDP (porta `9`) para ligar PCs/servidores na rede + verificação opcional por `ping`.
  * **`http`:** Aciona qualquer dispositivo ou automação com URLs `onUrl`, `offUrl` e `statusUrl` (Shelly, Tasmota, ESPHome, Node-RED).

---

## 2. Endpoints da API REST (`http://<IP_DA_TV_BOX>:1889`)

| Método | Endpoint | Função |
| :--- | :--- | :--- |
| `GET` | `/api/health` | Status do serviço, drivers ativos e contagem de dispositivos |
| `GET` | `/api/devices` | Lista todos os dispositivos com status em tempo real (`?refresh=1` força leitura) |
| `POST` | `/api/devices` | Cadastra ou atualiza um dispositivo (`tuya_local`, `wol` ou `http`) |
| `DELETE` | `/api/devices/<id>` | Remove um dispositivo |
| `GET` | `/api/devices/<id>/status` | Lê estado (`online`, `isOn`, `powerW`, `voltageV`, `currentMa`, `countdownSec`, `rawDps`) |
| `POST` | `/api/devices/<id>/set` | Envia ação genérica: `{"power": true}`, `{"countdown": 90}`, `{"commands": [...]}` ou `{"dps": {...}}` |
| `POST` | `/api/discover` | Executa varredura imediata na LAN (UDP `6666`/`6667`) e atualiza IPs/versões |
| `POST` | `/api/providers/tuya-cloud/sync` | Importa dispositivos e `local_key` da Tuya Cloud (herda credenciais de `/etc/tvbox-monitor/tuya.json`) |

---

## 3. Integração com o TV Box Monitor (`:1888`)
O **TV Box Monitor** (`projetos/monitor/monitor_api.py`) foi integrado para consultar a **Central IoT (`http://127.0.0.1:1889`)** como fonte primária (`source: "iot-hub-local"`):
* Leituras de potência (Watts/Volts/mA), acionamento do termostato do cooler e agendamento de desligamento (`countdown_1`) funcionam **100% offline na LAN**, mesmo se a assinatura gratuita da Tuya Cloud expirar novamente.
* Caso a Central IoT esteja parada, o Monitor mantém *fallback* automático para a Tuya Cloud API.

---

## 4. Instalação no Host (`<IP_DA_TV_BOX>`)

```bash
sudo apt-get update && sudo apt-get install -y python3-cryptography python3-venv
sudo mkdir -p /opt/iot-hub /etc/iot-hub
sudo python3 -m venv --system-site-packages /opt/iot-hub/.venv
sudo /opt/iot-hub/.venv/bin/pip install --no-cache-dir tinytuya

sudo cp projetos/iot-hub/iot_hub.py projetos/iot-hub/index.html /opt/iot-hub/
sudo cp projetos/iot-hub/iot-hub.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now iot-hub
```

Acesse em `http://<IP_DA_TV_BOX>:1889` e clique em **☁️ Importar Chaves Tuya** (uma única vez) e **🔍 Descobrir na Rede** para operar 100% local.
