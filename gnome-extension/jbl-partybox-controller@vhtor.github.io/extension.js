// SPDX-License-Identifier: GPL-3.0-or-later

import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import Pango from 'gi://Pango';
import Soup from 'gi://Soup?version=3.0';
import St from 'gi://St';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';
import * as Slider from 'resource:///org/gnome/shell/ui/slider.js';

const DAEMON_URL = 'http://127.0.0.1:47320';
const VOLUME_MAX = 32;

const TRANSLATIONS = {
    en: {
        checkingDaemon: 'Checking daemon...',
        powerOn: 'Power On',
        powerOff: 'Power Off',
        keepAwake: 'Keep awake',
        startupVolumeOff: 'Startup volume · Off',
        startupVolumePct: pct => `Startup volume · ${pct}%`,
        applyOnConnect: 'Apply on connect',
        refreshReconnect: 'Refresh / Reconnect',
        sendingCommand: 'Sending command...',
        daemonOffline: 'Local service offline',
        daemonOfflineHint: 'Start partybox-daemon (systemctl --user start partybox-daemon).',
        batteryPct: (pct, charging) => `Battery ${pct}%${charging ? ' ⚡' : ''}`,
        onAcPower: 'On AC power ⚡',
        connected: 'Connected',
        connectedWith: detail => `Connected · ${detail}`,
        muted: 'Muted',
        standbyDisconnected: 'Standby / Disconnected',
        errBluetoothOff: 'Bluetooth is off or unavailable on this computer.',
        errSpeakerOff: 'Speaker is completely powered off. Turn it on physically.',
        errConnectFailed: 'Could not connect to the speaker. Make sure it is on and disconnected from the JBL app.',
    },
    pt_BR: {
        checkingDaemon: 'Verificando daemon...',
        powerOn: 'Ligar',
        powerOff: 'Desligar',
        keepAwake: 'Manter ligada',
        startupVolumeOff: 'Volume inicial · Desativado',
        startupVolumePct: pct => `Volume inicial · ${pct}%`,
        applyOnConnect: 'Aplicar ao conectar',
        refreshReconnect: 'Atualizar / Reconectar',
        sendingCommand: 'Enviando comando...',
        daemonOffline: 'Serviço local desligado',
        daemonOfflineHint: 'Inicie o partybox-daemon (systemctl --user start partybox-daemon).',
        batteryPct: (pct, charging) => `Bateria ${pct}%${charging ? ' ⚡' : ''}`,
        onAcPower: 'Na tomada ⚡',
        connected: 'Conectada',
        connectedWith: detail => `Conectada · ${detail}`,
        muted: 'Mudo',
        standbyDisconnected: 'Standby / Desconectada',
        errBluetoothOff: 'Bluetooth desligado ou indisponível neste computador.',
        errSpeakerOff: 'A caixa está totalmente desligada, ligue-a fisicamente.',
        errConnectFailed: 'Não foi possível conectar à caixa. Verifique se ela está ligada e desconectada do app JBL.',
    },
};

function getLocaleStrings() {
    const langs = GLib.get_language_names();
    if (langs && langs.length > 0) {
        const primary = langs[0].toLowerCase().replace('-', '_');
        if (primary === 'pt_br' || primary.startsWith('pt_br.'))
            return TRANSLATIONS.pt_BR;
    }
    return TRANSLATIONS.en;
}

const PartyBoxIndicator = GObject.registerClass(
class PartyBoxIndicator extends PanelMenu.Button {
    _init(extension) {
        super._init(0.0, extension.metadata.name, false);

        this._str = getLocaleStrings();
        this._session = new Soup.Session({timeout: 15});
        this._state = null;
        this._updatingSlider = false;
        this._updatingStartupControls = false;
        this._volumeDebounceId = null;
        this._startupVolDebounceId = null;
        this._pollId = null;
        this._busy = false;

        this._jblIcon = Gio.icon_new_for_string(`${extension.path}/icons/jbl-partybox.svg`);
        this._jblMutedIcon = Gio.icon_new_for_string(`${extension.path}/icons/jbl-partybox-muted.svg`);

        // Panel icon + compact label
        const panelBox = new St.BoxLayout({style_class: 'partybox-panel-box'});
        this._panelIcon = new St.Icon({
            gicon: this._jblIcon,
            icon_size: 18,
            style_class: 'system-status-icon partybox-panel-disconnected',
        });
        this._panelLabel = new St.Label({
            text: '',
            y_align: Clutter.ActorAlign.CENTER,
            style_class: 'partybox-panel-label',
        });
        panelBox.add_child(this._panelIcon);
        panelBox.add_child(this._panelLabel);
        this.add_child(panelBox);

        this._buildMenu();

        this._menuOpenChangedId = this.menu.connect('open-state-changed', (_menu, isOpen) => {
            if (isOpen) {
                this._fetchStatus();
                this._restartPolling(2000);
            } else {
                this._restartPolling(6000);
            }
        });

        this._fetchStatus();
        this._restartPolling(6000);
    }

    _buildMenu() {
        const menu = this.menu;

        // Header: speaker name + status/battery
        const headerItem = new PopupMenu.PopupBaseMenuItem({reactive: false, can_focus: false});
        const headerBox = new St.BoxLayout({
            orientation: Clutter.Orientation.VERTICAL,
            style_class: 'partybox-header-box',
        });
        this._titleLabel = new St.Label({text: 'JBL PartyBox Stage 320', style_class: 'partybox-title'});
        this._subtitleLabel = new St.Label({text: this._str.checkingDaemon, style_class: 'partybox-subtitle'});
        headerBox.add_child(this._titleLabel);
        headerBox.add_child(this._subtitleLabel);
        headerItem.add_child(headerBox);
        menu.addMenuItem(headerItem);

        // Power row: Power On / Power Off
        const powerItem = new PopupMenu.PopupBaseMenuItem({reactive: false, can_focus: false});
        const powerRow = new St.BoxLayout({style_class: 'partybox-button-row', x_expand: true});

        const powerOnBtn = new St.Button({
            label: this._str.powerOn,
            style_class: 'partybox-btn partybox-btn-on',
            x_expand: true,
        });
        powerOnBtn.connect('clicked', () => this._sendCommand('POST', '/power/on'));

        const powerOffBtn = new St.Button({
            label: this._str.powerOff,
            style_class: 'partybox-btn partybox-btn-off',
            x_expand: true,
        });
        powerOffBtn.connect('clicked', () => this._sendCommand('POST', '/power/off'));

        powerRow.add_child(powerOnBtn);
        powerRow.add_child(powerOffBtn);
        powerItem.add_child(powerRow);
        menu.addMenuItem(powerItem);

        menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        // Volume slider + mute toggle
        const volItem = new PopupMenu.PopupBaseMenuItem({reactive: false, can_focus: false});
        const volRow = new St.BoxLayout({style_class: 'partybox-volume-row', x_expand: true});

        this._muteIcon = new St.Icon({icon_name: 'audio-volume-high-symbolic', icon_size: 16});
        const muteBtn = new St.Button({
            child: this._muteIcon,
            style_class: 'partybox-mute-btn',
            y_align: Clutter.ActorAlign.CENTER,
        });
        muteBtn.connect('clicked', () => this._sendCommand('POST', '/mute', {}));

        this._slider = new Slider.Slider(0);
        this._slider.x_expand = true;
        this._slider.connect('notify::value', () => {
            if (this._updatingSlider)
                return;
            const level = Math.round(this._slider.value * VOLUME_MAX);
            this._volLabel.text = `${Math.round((level / VOLUME_MAX) * 100)}%`;
            this._scheduleVolumeSend(level);
        });

        this._volLabel = new St.Label({
            text: '--%',
            y_align: Clutter.ActorAlign.CENTER,
            style_class: 'partybox-vol-label',
        });

        volRow.add_child(muteBtn);
        volRow.add_child(this._slider);
        volRow.add_child(this._volLabel);
        volItem.add_child(volRow);
        menu.addMenuItem(volItem);

        // Media controls row
        const mediaItem = new PopupMenu.PopupBaseMenuItem({reactive: false, can_focus: false});
        const mediaBox = new St.BoxLayout({
            orientation: Clutter.Orientation.VERTICAL,
            x_expand: true,
            style_class: 'partybox-media-row',
        });

        const mediaRow = new St.BoxLayout({
            style_class: 'partybox-media-row',
            x_align: Clutter.ActorAlign.CENTER,
            x_expand: true,
        });

        const prevBtn = new St.Button({
            child: new St.Icon({icon_name: 'media-skip-backward-symbolic', icon_size: 16}),
            style_class: 'partybox-media-btn',
        });
        prevBtn.connect('clicked', () => this._sendCommand('POST', '/media', {action: 'prev'}));

        this._playPauseIcon = new St.Icon({icon_name: 'media-playback-start-symbolic', icon_size: 16});
        const playPauseBtn = new St.Button({
            child: this._playPauseIcon,
            style_class: 'partybox-media-btn',
        });
        playPauseBtn.connect('clicked', () => this._sendCommand('POST', '/media', {action: 'toggle'}));

        const nextBtn = new St.Button({
            child: new St.Icon({icon_name: 'media-skip-forward-symbolic', icon_size: 16}),
            style_class: 'partybox-media-btn',
        });
        nextBtn.connect('clicked', () => this._sendCommand('POST', '/media', {action: 'next'}));

        mediaRow.add_child(prevBtn);
        mediaRow.add_child(playPauseBtn);
        mediaRow.add_child(nextBtn);
        mediaBox.add_child(mediaRow);

        this._trackLabel = new St.Label({text: '', style_class: 'partybox-track-label', visible: false});
        this._trackLabel.clutter_text.ellipsize = Pango.EllipsizeMode.END;
        mediaBox.add_child(this._trackLabel);

        mediaItem.add_child(mediaBox);
        menu.addMenuItem(mediaItem);

        // Error label (hidden unless needed)
        this._errorItem = new PopupMenu.PopupBaseMenuItem({reactive: false, can_focus: false});
        this._errorItem.visible = false;
        this._errorLabel = new St.Label({text: '', style_class: 'partybox-error-label'});
        this._errorLabel.clutter_text.line_wrap = true;
        this._errorLabel.clutter_text.line_wrap_mode = Pango.WrapMode.WORD_CHAR;
        this._errorItem.add_child(this._errorLabel);
        menu.addMenuItem(this._errorItem);

        menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        // Keep-awake toggle (audio pulse every 15m + BLE auto-wake)
        this._keepAwakeSwitch = new PopupMenu.PopupSwitchMenuItem(this._str.keepAwake, false);
        this._keepAwakeSwitch.connect('toggled', (_item, state) => {
            if (this._updatingStartupControls)
                return;
            this._sendCommand('POST', '/settings', {keep_awake: state});
        });
        menu.addMenuItem(this._keepAwakeSwitch);

        // Startup volume submenu (applied whenever the speaker connects)
        this._startupSubMenu = new PopupMenu.PopupSubMenuMenuItem(this._str.startupVolumeOff);

        this._startupSwitch = new PopupMenu.PopupSwitchMenuItem(this._str.applyOnConnect, false);
        this._startupSwitch.connect('toggled', (_item, state) => {
            if (this._updatingStartupControls)
                return;
            this._sendCommand('POST', '/settings', {startup_volume_enabled: state});
        });
        this._startupSubMenu.menu.addMenuItem(this._startupSwitch);

        const startupVolItem = new PopupMenu.PopupBaseMenuItem({reactive: false, can_focus: false});
        const startupVolRow = new St.BoxLayout({style_class: 'partybox-volume-row', x_expand: true});

        this._startupSlider = new Slider.Slider(0.7);
        this._startupSlider.x_expand = true;
        this._startupSlider.connect('notify::value', () => {
            if (this._updatingStartupControls)
                return;
            const pct = Math.round(this._startupSlider.value * 100);
            this._startupVolLabel.text = `${pct}%`;
            this._scheduleStartupVolumeSend(pct);
        });

        this._startupVolLabel = new St.Label({
            text: '70%',
            y_align: Clutter.ActorAlign.CENTER,
            style_class: 'partybox-vol-label',
        });

        startupVolRow.add_child(this._startupSlider);
        startupVolRow.add_child(this._startupVolLabel);
        startupVolItem.add_child(startupVolRow);
        this._startupSubMenu.menu.addMenuItem(startupVolItem);

        menu.addMenuItem(this._startupSubMenu);

        // Refresh / Reconnect action
        const refreshItem = new PopupMenu.PopupMenuItem(this._str.refreshReconnect);
        refreshItem.connect('activate', () => {
            if (this._state && this._state.connected)
                this._sendCommand('POST', '/refresh');
            else
                this._sendCommand('POST', '/connect');
        });
        menu.addMenuItem(refreshItem);
    }

    _restartPolling(intervalMs) {
        if (this._pollId) {
            GLib.source_remove(this._pollId);
            this._pollId = null;
        }
        this._pollId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, intervalMs, () => {
            if (!this._busy)
                this._fetchStatus();
            return GLib.SOURCE_CONTINUE;
        });
    }

    _scheduleVolumeSend(level) {
        if (this._volumeDebounceId) {
            GLib.source_remove(this._volumeDebounceId);
            this._volumeDebounceId = null;
        }
        this._volumeDebounceId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 120, () => {
            this._volumeDebounceId = null;
            this._sendCommand('POST', '/volume', {level});
            return GLib.SOURCE_REMOVE;
        });
    }

    _scheduleStartupVolumeSend(percent) {
        if (this._startupVolDebounceId) {
            GLib.source_remove(this._startupVolDebounceId);
            this._startupVolDebounceId = null;
        }
        this._startupVolDebounceId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 180, () => {
            this._startupVolDebounceId = null;
            this._sendCommand('POST', '/settings', {startup_volume_percent: percent});
            return GLib.SOURCE_REMOVE;
        });
    }

    _request(method, path, payload, callback) {
        if (!this._session)
            return;
        const msg = Soup.Message.new(method, `${DAEMON_URL}${path}`);
        if (payload !== undefined && payload !== null) {
            const bytes = new GLib.Bytes(new TextEncoder().encode(JSON.stringify(payload)));
            msg.set_request_body_from_bytes('application/json', bytes);
        }

        this._session.send_and_read_async(msg, GLib.PRIORITY_DEFAULT, null, (session, res) => {
            if (!this._session)
                return;
            try {
                const bytes = session.send_and_read_finish(res);
                const text = new TextDecoder().decode(bytes.get_data());
                const json = JSON.parse(text);
                callback(null, json);
            } catch (err) {
                callback(err, null);
            }
        });
    }

    _fetchStatus() {
        this._request('GET', '/status', null, (err, data) => {
            if (err || !data) {
                this._showDaemonOffline();
                return;
            }
            this._applyState(data.state, data.ok ? null : data.error);
        });
    }

    _sendCommand(method, path, payload = null) {
        this._busy = true;
        this._subtitleLabel.text = this._str.sendingCommand;
        this._request(method, path, payload, (err, data) => {
            this._busy = false;
            if (err || !data) {
                this._showDaemonOffline();
                return;
            }
            this._applyState(data.state, data.ok ? null : data.error);
        });
    }

    _showDaemonOffline() {
        this._state = null;
        this._panelIcon.add_style_class_name('partybox-panel-disconnected');
        this._panelLabel.text = '';
        this._subtitleLabel.text = this._str.daemonOffline;
        this._errorLabel.text = this._str.daemonOfflineHint;
        this._errorItem.visible = true;
    }

    _applyState(state, errorText = null) {
        if (!state)
            return;
        this._state = state;
        this._titleLabel.text = state.speaker_name || 'JBL PartyBox Stage 320';

        if (state.connected) {
            this._panelIcon.remove_style_class_name('partybox-panel-disconnected');
            const batStr = state.battery !== null && state.battery !== undefined
                ? this._str.batteryPct(state.battery, state.charging)
                : (state.charging ? this._str.onAcPower : this._str.connected);
            this._subtitleLabel.text = this._str.connectedWith(batStr);

            if (state.mute) {
                this._panelIcon.gicon = this._jblMutedIcon;
                this._muteIcon.icon_name = 'audio-volume-muted-symbolic';
                this._panelLabel.text = this._str.muted;
            } else {
                this._panelIcon.gicon = this._jblIcon;
                this._muteIcon.icon_name = 'audio-volume-high-symbolic';
                this._panelLabel.text = state.volume_percent !== null && state.volume_percent !== undefined
                    ? `${state.volume_percent}%`
                    : '';
            }

            if (state.volume !== null && state.volume !== undefined) {
                this._updatingSlider = true;
                this._slider.value = state.volume / (state.volume_max || VOLUME_MAX);
                this._updatingSlider = false;
                this._volLabel.text = `${state.volume_percent ?? Math.round((state.volume / VOLUME_MAX) * 100)}%`;
            }

            this._playPauseIcon.icon_name = state.playback_status === 'playing'
                ? 'media-playback-pause-symbolic'
                : 'media-playback-start-symbolic';

            const trackParts = [state.song, state.artist].filter(Boolean);
            if (trackParts.length > 0) {
                this._trackLabel.text = trackParts.join(' — ');
                this._trackLabel.visible = true;
            } else {
                this._trackLabel.visible = false;
            }
        } else {
            this._panelIcon.gicon = this._jblIcon;
            this._panelIcon.add_style_class_name('partybox-panel-disconnected');
            this._panelLabel.text = '';
            this._subtitleLabel.text = this._str.standbyDisconnected;
            this._volLabel.text = '--%';
            this._trackLabel.visible = false;
        }

        const localizedCodeErr = {
            bluetooth_off: this._str.errBluetoothOff,
            speaker_off: this._str.errSpeakerOff,
            connect_failed: this._str.errConnectFailed,
        }[state.last_error_code];
        const errMsg = localizedCodeErr || errorText || state.last_error;
        if (errMsg && !state.connected) {
            this._errorLabel.text = errMsg;
            this._errorItem.visible = true;
        } else {
            this._errorItem.visible = false;
        }

        if (
            state.startup_volume_enabled !== undefined ||
            state.startup_volume_percent !== undefined ||
            state.keep_awake !== undefined
        ) {
            const enabled = Boolean(state.startup_volume_enabled);
            const pct = state.startup_volume_percent ?? 70;
            this._updatingStartupControls = true;
            this._keepAwakeSwitch.setToggleState(Boolean(state.keep_awake));
            this._startupSwitch.setToggleState(enabled);
            this._startupSlider.value = pct / 100.0;
            this._startupVolLabel.text = `${pct}%`;
            this._startupSubMenu.label.text = enabled
                ? this._str.startupVolumePct(pct)
                : this._str.startupVolumeOff;
            this._updatingStartupControls = false;
        }
    }

    destroy() {
        if (this._pollId) {
            GLib.source_remove(this._pollId);
            this._pollId = null;
        }
        if (this._volumeDebounceId) {
            GLib.source_remove(this._volumeDebounceId);
            this._volumeDebounceId = null;
        }
        if (this._startupVolDebounceId) {
            GLib.source_remove(this._startupVolDebounceId);
            this._startupVolDebounceId = null;
        }
        if (this._menuOpenChangedId && this.menu) {
            this.menu.disconnect(this._menuOpenChangedId);
            this._menuOpenChangedId = null;
        }
        if (this._session) {
            this._session.abort();
            this._session = null;
        }
        this._jblIcon = null;
        this._jblMutedIcon = null;
        this._state = null;
        this._str = null;
        super.destroy();
    }
});

export default class PartyBoxExtension extends Extension {
    enable() {
        this._indicator = new PartyBoxIndicator(this);
        Main.panel.addToStatusArea(this.uuid, this._indicator);
    }

    disable() {
        this._indicator?.destroy();
        this._indicator = null;
    }
}
