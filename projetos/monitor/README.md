# 🖥️ TV Box Monitor — Gerenciador de Tarefas & Tomadinha Tuya

Painel web ultraleve estilo **Gerenciador de Tarefas do Windows 11** projetado para a TV Box `R001` (`Allwinner H313 ARM64`, `1 GB RAM`).

## Recursos
- **Desempenho em tempo real:** CPU (% + temperatura + frequência + núcleos), Memória (**RAM + ZRAM + Swapfile** separados), Discos (MicroSD + HD Externo), Rede (`end0`) e **⚡ Tomadinha Tuya** (Watts, Volts, mA, estimativa mensal em R\$).
- **Containers & Processos:** Uso de CPU e RAM por container Docker (`docker stats`) e principais processos Linux.
- **Desligamento Seguro Agendado:** Agenda `poweroff` no Linux para `X` minutos e arma o timer interno `countdown_1` (90s) na Tomadinha Tuya para cortar a energia da fonte somente após o sistema desmontar com segurança.

## Instalação na TV Box (Host)

1. Copie os arquivos para `/opt/tvbox-monitor/`:
   ```bash
   sudo mkdir -p /opt/tvbox-monitor /etc/tvbox-monitor
   sudo cp monitor_api.py index.html /opt/tvbox-monitor/
   sudo cp tuya-config.example.json /etc/tvbox-monitor/tuya.json
   ```

2. Edite `/etc/tvbox-monitor/tuya.json` com suas credenciais Tuya (`accessId`, `accessSecret`, `deviceId`).

3. Instale e ative o serviço `systemd` (limitado a `45M` de RAM):
   ```bash
   sudo cp tvbox-monitor.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now tvbox-monitor
   ```

4. Acesse no navegador:
   - `http://<IP_DA_TV_BOX>:1888`
   - No **CasaOS**, adicione um **App Link / Atalho Externo** apontando para `http://<IP_DA_TV_BOX>:1888` para abrir em 1 clique direto da tela inicial.
