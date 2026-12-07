# JBL PartyBox Stage 320 — Controlador para Linux e Windows

Controlador desktop para a **JBL PartyBox Stage 320** com interface na barra de tarefas:
- **Linux**: extensão nativa para **GNOME Shell (45–50)** na barra superior + serviço local `partybox-daemon`.
- **Windows**: ícone na **bandeja do sistema (System Tray)** com janela popup estilo Windows 11.

## Recursos (v1)
- **Energia e bateria**: ligar/acordar à distância (quando em *standby* BLE), desligar, ver porcentagem da bateria e se está carregando.
- **Volume e mídia**: slider de volume (`0–32`), botão de mudo, play/pause, faixa anterior e próxima.
- **Reconexão inteligente**: descobre automaticamente o endereço BLE rotativo da PartyBox (`fddf`) e, no Linux, usa fallback Classic Bluetooth ATT/L2CAP (PSM 31) se o áudio A2DP ocultar o BLE.

> **Nota sobre ligar à distância:** funciona quando a caixa está em **standby** (na tomada ou em repouso recente, com o rádio BLE ativo). Se ela foi desligada completamente no botão físico e perdeu energia do rádio, é necessário ligar fisicamente.
> **Nota sobre o app no celular:** a PartyBox aceita apenas **1 conexão de controle** por vez — feche o app oficial JBL no celular se o PC não conseguir conectar.

## Instalação no Linux (GNOME)

```bash
chmod +x scripts/install-linux.sh
./scripts/install-linux.sh
```

Isso instala e inicia o serviço `partybox-daemon` via `systemd --user` e instala/habilita a extensão `partybox-controller@local`.
No Wayland, pode ser necessário sair e entrar na sessão (logout/login) uma vez para o GNOME Shell carregar a nova extensão.

## Uso no Windows (System Tray)

1. Copie a pasta `jbl-partybox-controller` para o Windows (com Python 3.10+ instalado).
2. Pareie a JBL PartyBox Stage 320 no Bluetooth do Windows (opcional para BLE, recomendado).
3. Dê duplo clique em `windows-tray\start-partybox.bat`.

Um ícone laranja/cinza aparecerá na bandeja do sistema (perto do relógio). Clique nele para abrir o painel flutuante ou clique com o botão direito para atalhos rápidos.

## Linha de comando (CLI)

```bash
partybox-ctl status
partybox-ctl on
partybox-ctl off
partybox-ctl volume 16
partybox-ctl mute toggle
partybox-ctl media toggle
```
