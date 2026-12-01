# 🖥️ TV Box Monitor — Gerenciador de Tarefas & Tomadinha Tuya

> **Objetivo:** Fornecer uma interface estilo **Gerenciador de Tarefas do Windows 11** ultraleve (sem dependências pesadas como Grafana/Netdata) rodando direto no host na porta **`1888`**, unindo telemetria do Linux/Docker com o wattímetro e o timer interno da **Tomadinha Inteligente (Tuya / Smart Life)**.

---

## 1. Arquitetura e Consumo de RAM
* **Backend (`projetos/monitor/monitor_api.py`):** Servidor HTTP em **Python 3 puro** (apenas biblioteca padrão, zero `pip install`), limitado via `systemd` a `MemoryMax=45M` (consumo típico ~12–18 MB).
* **Frontend (`projetos/monitor/index.html`):** HTML/CSS/Canvas puro em modo escuro com gráficos de 60 segundos em tempo real:
  * **CPU:** Uso total, por núcleo, temperatura do SoC (`thermal_zone0`), frequência e *load average*.
  * **Memória:** Separação real entre **RAM (`978 MiB`)**, **ZRAM (`489 MiB`)** e **Swapfile (`2 GiB`)**.
  * **Discos:** Uso do MicroSD principal (`/`) e do HD Externo removível (quando montado).
  * **Rede (`end0`):** Download/Upload em tempo real.
  * **Containers & Processos:** Tabela com `docker stats --no-stream` (com cache de `10s` + trava contra concorrência no backend e pausa automática quando a aba do navegador está em segundo plano, evitando sobrecarga contínua no `dockerd`) e Top processos Linux (`ps`).
  * **⚡ Tomadinha Tuya:** Leitura dos *Data Points* `cur_power` (W), `cur_voltage` (V), `cur_current` (mA), `add_ele` (kWh) e estimativa de gasto mensal em R\$.
  * **❄️ Resfriamento Automático (Termostato):** Controle inteligente de uma **segunda tomada Tuya** dedicada ao cooler/ventoinha, mantendo-a em *standby* silencioso abaixo da temperatura-alvo e ligando automaticamente ao ultrapassar o limite configurado.

---

## 2. Central Tuya Configurável, Termostato do Cooler & Desligamento Seguro
O painel integra nativamente a **[Central IoT (`:1889`)](21-projeto-central-iot-gateway-local.md)** como fonte primária **100% local na LAN** (sem depender da expiração do *IoT Core* na nuvem), mantendo *fallback* automático para a **Tuya / Smart Life Cloud API**:

* **Seletor de Tomadas Tuya (`GET /api/monitor/tuya/devices`):** Lista os dispositivos da sua casa Tuya (`homeId`), mostrando status Online/Offline e leitura de Watts para escolher qual tomada monitorar e salvar em `/etc/tvbox-monitor/tuya.json` (`POST /api/monitor/tuya/config`).
* **❄️ Modo Termostato / Resfriamento (`GET /api/monitor/cooling`, `POST /api/monitor/cooling/config`, `POST /api/monitor/cooling/power`):**
  * Como as portas USB da placa `X96Q v5.1` possuem linha de **5V contínua** (sem MOSFET de corte por software), o Monitor gerencia uma **segunda tomada Tuya** (bloqueando a seleção acidental da tomada principal da TV Box) para controlar um cooler USB externo.
  * **Histerese e Cooldown Anti-Clique:** Liga automaticamente quando `thermal_zone0 ≥ onTempC` (padrão `62 °C`) e só retorna ao *standby* quando `≤ offTempC` (padrão `52 °C`) após o tempo mínimo ligado (`minRunSec`, padrão `120s`), evitando liga/desliga repetitivo no relé.
  * Inclui gráfico de temperatura do SoC, botões de acionamento manual e histórico recente de eventos.
* **🔒 Trava de Segurança por Consumo (`< X Watts`):** Se ativada (padrão `2.0 W`), bloqueia o desligamento manual da tomada com HTTP `409` caso o consumo esteja acima do limite configurado (impedindo corte acidental com a TV Box ainda ativa).
* **📡 Hook Automático com o Controle Remoto IR (`POST /api/monitor/shutdown/hook`):** Quando habilitado (`autoCutOnPoweroff: true`), apertar **Power** no controle remoto (`tvbox-remote-hub.py`) arma o `countdown_1` da tomada Tuya selecionada (padrão `90s`) antes de executar `systemctl poweroff`.
* **⏱️ Agendamento de Desligamento (`countdown_1`):**
  1. **Desligar TV Box + Cortar Tomada (`mode: "tvbox"`):** Aguarda `X` minutos, envia `countdown_1` (ex.: `90s`) para a tomada Tuya e executa `sync` + `poweroff`.
  2. **Timer só na Tomada (`mode: "plug_only"`):** Envia `countdown_1 = X * 60` direto para a tomada sem desligar a TV Box (ideal para outro aparelho).
* **🔌 Desligamento Completo das Portas USB:** Com o sistema rodando no MicroSD WD 32 GB, o hook `/lib/systemd/system-shutdown/spindown-hdd.sh` executa `sdparm --command=stop` + `hdparm -y` nos discos `/dev/sd?`, desautoriza dispositivos USB (`authorized = 0`) e faz `unbind` dos controladores `ehci-platform`, `ohci-platform` e `usb1-vbus`. Também é possível ejetar/montar o HD Externo diretamente pela aba **Discos** do Monitor.

---

## 3. Instalação no Host (`<IP_DA_TV_BOX>`)

```bash
sudo mkdir -p /opt/tvbox-monitor /etc/tvbox-monitor
sudo cp projetos/monitor/monitor_api.py projetos/monitor/index.html /opt/tvbox-monitor/
sudo cp projetos/monitor/tuya-config.example.json /etc/tvbox-monitor/tuya.json
sudo nano /etc/tvbox-monitor/tuya.json   # Preencher accessId, accessSecret e deviceId

sudo cp projetos/monitor/tvbox-monitor.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now tvbox-monitor
```

Acesse em `http://<IP_DA_TV_BOX>:1888` (e fixe como atalho de App no **CasaOS** se desejar acesso rápido pela tela inicial).
