# 📡 Manual do Controle Remoto IR — Calibrador e Central de Ações

A TV Box `R001` (`X96Q v5.1`) possui um receptor infravermelho nativo integrado à placa mãe (`sunxi-ir`). Com a **Central do Controle Remoto Web**, você conta com um controle virtual interativo idêntico ao físico, gerenciador visual da trava de segurança, catálogo de APIs/ações locais e controle do LED físico de status frontal.

---

## 🎯 1. Como Acessar a Central do Controle Remoto

Você pode abrir o painel de calibragem e ações de duas formas:

1. **Pelo CasaOS:** Clique no atalho **"Controle Remoto"** na tela inicial do CasaOS (`http://tvbox.local` ou `http://<IP_DA_TV_BOX>`).
2. **Pelo Link Direto:** Acesse no navegador:
   - **`http://tvbox.local:1886`** (ou `http://<IP_DA_TV_BOX>:1886`).

---

## 🎮 2. Navegação em Abas & Separação Arquitetural

Para garantir segurança total e usabilidade sem atritos, o sistema separa de forma estrita a **Calibragem de Hardware (Sensor IR)** da **Atribuição de Funções (Software)**:

1. **🎮 Teclas & Funções (Aba Principal):**
   - Esta aba é onde você escolhe o que cada botão do controle faz (Desligar, Reiniciar, Limpar RAM, Containers ou APIs).
   - **Zero risco de sobrescrever hardware:** O código físico infravermelho (`0x...`) é protegido contra alterações acidentais nesta aba.
   - **Atribuição Rápida pelo Simulador:** Basta clicar em qualquer tecla no controle virtual à esquerda para selecionar o botão, escolher a ação no menu suspenso e salvar.
   - **Edição Direta na Tabela Geral:** Cada linha da tabela de teclas possui um menu suspenso `<select>` embutido. Você pode alterar a ação de qualquer botão com apenas 1 clique direto na linha!

2. **⚡ Sequências & Combos (Macros de Múltiplas Teclas):**
   - Permite disparar qualquer ação ou script através de uma **sequência composta de botões** (ex: `SETUP ➔ 1` reinicia o servidor, `1 ➔ 2 ➔ 3` limpa a memória RAM, `OK ➔ OK ➔ OK` pausa contêineres).
   - **Dois Modos de Gravação:**
     - 🖱️ **Clicando no Controle Virtual:** Clique nos botões do simulador na ordem que desejar.
     - 🔴 **Com o Controle Remoto Real:** Aponte o controle físico para a TV Box e aperte a sequência. O sensor captura os pulsos na ordem exata!
   - O daemon processa as sequências com timeout dinâmico e executa a ação imediatamente ao completar o combo.

3. **📡 Parear Controle (IR - Hardware):**
   - Aba exclusiva para calibrar o hardware do sensor quando você estiver utilizando um novo controle remoto físico.
   - Aqui você associa o sinal infravermelho (`Scancode` em Hexadecimal) ao nome do botão (Power, OK, 1, 2, Cima, Baixo, etc.), sem alterar as funções lógicas já atribuídas.
   - As teclas já pareadas recebem um ponto verde luminoso no simulador.

---

## 🔐 3. Trava de Segurança Geral (Anti-Acidentes)

Como TV Boxes compartilham códigos infravermelhos com TVs da sala (como LG ou Samsung), o sistema vem blindado com uma **Sequência de Desbloqueio** antes de executar ações críticas (como desligar ou reiniciar):

### Dois Modos Fáceis de Gravar a Sequência:

1. **🖱️ Modo 1: Clicar no Controle Virtual:**
   - Clique em **"▶️ Gravar Clicando no Controle"**. O controle virtual se acenderá em ciano.
   - Clique nos botões na ordem desejada (ex: `1`, `2`, `3` ou `APP`, `OK`). As etiquetas aparecem em tempo real na tela.
   - Clique em **"💾 Salvar Esta Sequência"**.
2. **🔴 Modo 2: Gravar com o Controle Real:**
   - Clique em **"🔴 Gravar com Controle Real"**.
   - Aponte o controle físico para a TV Box e pressione as teclas. O receptor IR captura cada sinal e adiciona à sequência na hora!
   - Clique em **"💾 Salvar Esta Sequência"**.

### Como Funciona o Desbloqueio no Dia a Dia:

- Quando o servidor recebe a sequência correta (seja pelo controle físico ou clicando no simulador), a trava se abre instantaneamente.
- O topo da tela fica **verde com contador regressivo** (`🔓 DESBLOQUEADO (15s restantes)`).
- **Feedback Físico no LED Bicolor da TV Box:** Enquanto o controle estiver desbloqueado, a luz frontal da TV Box **pisca suavemente alternando entre Vermelho e Azul** a cada ~450ms. O indicador virtual no topo da tela pisca em sincronia exata!
- Quando os 15 segundos terminam (ou ao clicar em "Bloquear Agora"), a TV Box volta automaticamente a ficar **100% AZUL contínua**.
- Durante esses 15 segundos, qualquer ação protegida (como Power) é autorizada e executada com segurança!

---

## ⚡ 4. Catálogo de Funções & APIs Locais

A Central possui uma área dedicada para gerenciar todas as automações e APIs do servidor:

1. **Ações do Sistema Pré-configuradas:**
   - 🛑 **Desligar Servidor (`poweroff`)**: Executa `sync` duplo, aciona o LED vermelho de Standby frontal e despacha o encerramento limpo para o systemd (que aciona o spin-down mecânico SCSI e desliga o LED do HD USB via `systemd-shutdown` — ver [Doc 05 - Seção 5.3](05-pos-instalacao-e-otimizacao.md#53-desligamento-do-hd-usb-spin-down-mecanico-e-apagamento-do-led)).
   - 🔄 **Reiniciar TV Box (`reboot`)**: Reinicia o sistema operacional.
   - 🧹 **Limpar Memória RAM (`drop_caches`)**: Executa `echo 3 > /proc/sys/vm/drop_caches`.
2. **APIs e Contêineres Locais:**
   - 🖥️ **Ligar/Desligar TelaP2P**: Alterna o contêiner Docker `tela` (WebRTC).
   - 🧩 **Webhook Node-RED**: Dispara `http://127.0.0.1:1880/api/remote-action`.
3. **Criar Nova Ação ou API Personalizada (`➕ Nova API / Ação`):**
   - Você pode cadastrar qualquer endpoint HTTP (`GET`), contêiner Docker (`start`/`stop`) ou script Bash customizado.
   - Cada ação na biblioteca possui um botão **⚡ Testar** para validar a execução direto pelo navegador antes de associar a qualquer botão físico!

---

## 💡 5. Controle do LED Físico Frontal Bicolor (Azul & Vermelho)

A placa da TV Box `X96Q v5.1` possui um LED frontal duplo (**Bicolor**) comutado pelo pino **`PH5` (GPIO 229)** do SoC Allwinner H313, controlado nativamente em Python via `python3-libgpiod` (`gpiochip0`):

- **Lógica de Hardware Complementar:**
  - **Pino 229 = `1` (HIGH) ➔ LED AZUL:** Indica que o sistema Linux está ligado e operando normalmente.
  - **Pino 229 = `0` (LOW) ➔ LED VERMELHO:** Indica modo **Standby / Desligado**.
- **Feedback Visual Configurável (Recepção de Comandos):** Na aba **"💡 Luzes Bicolor"** (`http://tvbox.local:1886`), você pode personalizar e testar a cor em repouso (`Azul` ou `Vermelho`) e os padrões de piscada (quantidade de piscadas, duração em `ms`, intervalo e cor) para cada situação:
  - 📡 **Tecla Recebida (Sinal IR):** Padrão inicial de `1x` piscada de `200ms` ao receber qualquer tecla.
  - ✅ **Ação Executada com Sucesso:** Padrão inicial de `2x` piscadas de `150ms` para confirmar visualmente que o comando rodou.
  - 🔒 **Bloqueado pela Trava / Sem Ação:** Padrão inicial de `1x` piscada longa de `500ms` quando a trava impede a ação ou a tecla não possui função.
- **Indicação de Standby / Desligamento:** Ao executar o comando de desligar (`poweroff`), o daemon aciona o pino em `0` (Vermelho fixo) antes de desmontar os discos, mantendo a TV Box em standby com a luz vermelha contínua.
- **Controles Manuais na Aba "💡 Luzes Bicolor":**
  - 🔵 **Deixar Azul:** Força estado ativo normal (`val = 1`).
  - 🔴 **Deixar Vermelho:** Força estado de repouso (`val = 0`).
  - ✨ **Simular Piscar IR / Testar Padrão:** Dispara o padrão configurado para validar visualmente na hora.
  - 🚨 **Alternar Cores 4x:** Efeito de alarme/alerta alternando azul e vermelho.

---

## 🛠️ 6. Anatomia Técnica e Serviço em Background

- **Sensor e Driver:** O sensor `sunxi-ir` opera no barramento SoC da Allwinner H313 e é **auto-detectado dinamicamente** via `/sys/class/rc/rc*/input*/event*` (adaptando-se automaticamente caso o número do nó mude entre reinicializações do sistema, ex: `event0` ou `event5`).
- **Protocolo de Rádio IR:** Configurado exclusivamente para o protocolo **`nec`** (`ir-keytable -p nec`), eliminando ruídos.
- **Filtro de Repetição (Debounce):** Configurado em `300ms`, evitando disparos repetidos acidentais.
- **Servidor Web Dual-Stack (IPv4 + IPv6):** O daemon roda um servidor HTTP multithread assíncrono em `[::]:1886` com `IPV6_V6ONLY = 0`, garantindo conexão instantânea sem timeouts seja resolvido via IPv4 (`http://<IP_DA_TV_BOX>:1886`) ou via mDNS IPv6 do Windows (`http://tvbox.local:1886`).
- **Daemon do Sistema (`systemd`):**
  - O serviço roda em background como `tvbox-remote-hub.service`.
  - As ações e o controle do LED funcionam **24/7 mesmo se nenhum navegador estiver aberto**.
  - Consome apenas **~11-13 MB de memória RAM**, respeitando rigorosamente o limite de 1 GB da TV Box.
- **Proteção do Cliente Web Contra Vazamento de RAM (Anti Fork-Bomb de SSE):**
  - A comunicação em tempo real entre o navegador e o sensor IR utiliza *Server-Sent Events* (`EventSource('/api/events')`).
  - O cliente web possui trava de reconexão única com fechamento explícito (`activeEvtSource.close()` + `sseReconnectTimer` único). Caso a TV Box seja desligada ou reiniciada, o navegador não acumula conexões zumbis em cascata exponencial ($2^N$), mantendo o consumo de memória RAM do navegador no PC cliente estável em ~20-30 MB mesmo com a aba aberta indefinidamente em segundo plano.
  - Conta também com reconexão inteligente orientada por visibilidade (`visibilitychange`) e liberação de sockets ao sair (`beforeunload`).

---

## 🩺 7. Comandos de Manutenção via SSH

```bash
# Ver status do serviço
systemctl status tvbox-remote-hub.service

# Reiniciar o serviço
systemctl restart tvbox-remote-hub.service

# Inspecionar arquivo de configurações e botões salvos
cat /etc/tvbox-remote/config.json

# Testar pulso do LED vermelho manualmente
echo 0 > /sys/class/leds/red:disk-activity/brightness && sleep 0.2 && echo 1 > /sys/class/leds/red:disk-activity/brightness
```
