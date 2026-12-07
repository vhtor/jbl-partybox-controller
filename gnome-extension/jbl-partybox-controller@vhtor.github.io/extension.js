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
        checkingDaemon: 'Checking service...',
        powerOn: 'Power On',
        powerOff: 'Power Off',
        poweringOn: 'Powering on...',
        poweringOff: 'Powering off...',
        poweringOnStatus: '● Powering on speaker...',
        poweringOffStatus: '● Powering off speaker...',
        keepAwake: 'Keep awake',
        startupVolumeOnConnect: 'Startup volume on connect',
        sendingCommand: 'Sending command...',
        daemonOffline: 'Local service offline',
        daemonOfflineHint: 'Start partybox-daemon (systemctl --user start partybox-daemon).',
        batteryPct: (pct, charging) => `Battery ${pct}%${charging ? ' ⚡' : ''}`,
        onAcPower: 'On AC power ⚡',
        connected: '● Connected',
        connectedWith: detail => `● Connected · ${detail}`,
        muted: 'Muted',
        standbyDisconnected: '● Standby / Disconnected',
        errBluetoothOff: 'Bluetooth is off or unavailable on this computer.',
        errSpeakerOff: 'Speaker is completely powered off. Turn it on physically.',
        errConnectFailed: 'Could not connect to the speaker. Make sure it is on and disconnected from the JBL app.',
    },
    pt_BR: {
        checkingDaemon: 'Procurando caixa...',
        powerOn: 'Ligar',
        powerOff: 'Desligar',
        poweringOn: 'Ligando...',
        poweringOff: 'Desligando...',
        poweringOnStatus: '● Ligando caixa...',
        poweringOffStatus: '● Desligando caixa...',
        keepAwake: 'Manter ligada',
        startupVolumeOnConnect: 'Volume inicial ao conectar',
        sendingCommand: 'Enviando comando...',
        daemonOffline: 'Serviço local desligado',
        daemonOfflineHint: 'Inicie o partybox-daemon (systemctl --user start partybox-daemon).',
        batteryPct: (pct, charging) => `Bateria ${pct}%${charging ? ' ⚡' : ''}`,
        onAcPower: 'Na tomada ⚡',
        connected: '● Conectada',
        connectedWith: detail => `● Conectada · ${detail}`,
        muted: 'Mudo',
        standbyDisconnected: '● Standby / Desconectada',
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
        this._powerBusy = false;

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

    _setPowerBusy(busy, mode = null) {
        this._powerBusy = busy;
        if (this._container) {
            this._container.reactive = !busy;
            if (busy)
                this._container.add_style_class_name('partybox-busy');
            else
                this._container.remove_style_class_name('partybox-busy');
        }
        if (busy) {
            this._powerOnBtn.label = mode === 'on' ? this._str.poweringOn : this._str.powerOn;
            this._powerOffBtn.label = mode === 'off' ? this._str.poweringOff : this._str.powerOff;
            this._subtitleLabel.remove_style_class_name('partybox-subtitle-connected');
            this._subtitleLabel.add_style_class_name('partybox-subtitle-busy');
            this._subtitleLabel.text = mode === 'on'
                ? this._str.poweringOnStatus
                : this._str.poweringOffStatus;
            this._errorLabel.visible = false;
        } else {
            this._powerOnBtn.label = this._str.powerOn;
            this._powerOffBtn.label = this._str.powerOff;
            this._subtitleLabel.remove_style_class_name('partybox-subtitle-busy');
        }
    }

    _sendPowerCommand(mode) {
        if (this._powerBusy)
            return;
        this._busy = true;
        this._setPowerBusy(true, mode);
        const path = mode === 'on' ? '/power/on' : '/power/off';
        this._request('POST', path, null, (err, data) => {
            this._busy = false;
            this._setPowerBusy(false);
            if (err || !data) {
                this._showDaemonOffline();
                return;
            }
            this._applyState(data.state, data.ok ? null : data.error);
        });
    }

    _buildMenu() {
        const rootItem = new PopupMenu.PopupBaseMenuItem({
            reactive: false,
            can_focus: false,
            style_class: 'partybox-root-item',
        });

        const container = new St.BoxLayout({
            orientation: Clutter.Orientation.VERTICAL,
            style_class: 'partybox-container',
            x_expand: true,
        });
        this._container = container;

        // Header: JBL badge + title/status (tight spacing) + compact refresh button
        const headerRow = new St.BoxLayout({
            style_class: 'partybox-header-row',
            x_expand: true,
        });

        const badge = new St.Label({
            text: 'JBL',
            style_class: 'partybox-badge',
            y_align: Clutter.ActorAlign.CENTER,
        });

        const titleCol = new St.BoxLayout({
            orientation: Clutter.Orientation.VERTICAL,
            style_class: 'partybox-title-col',
            x_expand: true,
            y_align: Clutter.ActorAlign.CENTER,
        });
        this._titleLabel = new St.Label({
            text: 'JBL PartyBox Stage 320',
            style_class: 'partybox-title',
        });
        this._subtitleLabel = new St.Label({
            text: this._str.checkingDaemon,
            style_class: 'partybox-subtitle',
        });
        titleCol.add_child(this._titleLabel);
        titleCol.add_child(this._subtitleLabel);

        const refreshBtn = new St.Button({
            child: new St.Icon({icon_name: 'view-refresh-symbolic', icon_size: 15}),
            style_class: 'partybox-refresh-btn',
            y_align: Clutter.ActorAlign.CENTER,
        });
        refreshBtn.connect('clicked', () => {
            if (this._state && this._state.connected)
                this._sendCommand('POST', '/refresh');
            else
                this._sendCommand('POST', '/connect');
        });

        headerRow.add_child(badge);
        headerRow.add_child(titleCol);
        headerRow.add_child(refreshBtn);
        container.add_child(headerRow);

        // Power row: Power On / Power Off
        const powerRow = new St.BoxLayout({
            style_class: 'partybox-button-row',
            x_expand: true,
        });

        const powerOnBtn = new St.Button({
            label: this._str.powerOn,
            style_class: 'partybox-btn partybox-btn-on',
            x_expand: true,
        });
        powerOnBtn.connect('clicked', () => this._sendPowerCommand('on'));
        this._powerOnBtn = powerOnBtn;

        const powerOffBtn = new St.Button({
            label: this._str.powerOff,
            style_class: 'partybox-btn partybox-btn-off',
            x_expand: true,
        });
        powerOffBtn.connect('clicked', () => this._sendPowerCommand('off'));
        this._powerOffBtn = powerOffBtn;

        powerRow.add_child(powerOnBtn);
        powerRow.add_child(powerOffBtn);
        container.add_child(powerRow);

        // Volume card
        const volCard = new St.BoxLayout({
            style_class: 'partybox-card partybox-volume-card',
            x_expand: true,
        });

        this._muteIcon = new St.Icon({icon_name: 'audio-volume-high-symbolic', icon_size: 15});
        this._muteBtn = new St.Button({
            child: this._muteIcon,
            style_class: 'partybox-mute-btn',
            y_align: Clutter.ActorAlign.CENTER,
        });
        this._muteBtn.connect('clicked', () => this._sendCommand('POST', '/mute', {}));

        this._slider = new Slider.Slider(0);
        this._slider.add_style_class_name('partybox-slider');
        this._slider.x_expand = true;
        this._slider.connect('notify::value', () => {
            if (this._updatingSlider)
                return;
            const level = Math.round(this._slider.value * VOLUME_MAX);
            if (!this._volEntry.clutter_text.has_key_focus())
                this._volEntry.text = `${Math.round((level / VOLUME_MAX) * 100)}%`;
            this._scheduleVolumeSend(level);
        });

        const volMinusBtn = new St.Button({
            label: '-',
            style_class: 'partybox-step-btn',
            y_align: Clutter.ActorAlign.CENTER,
        });
        volMinusBtn.connect('clicked', () => this._stepVolume(-1));

        const volPlusBtn = new St.Button({
            label: '+',
            style_class: 'partybox-step-btn',
            y_align: Clutter.ActorAlign.CENTER,
        });
        volPlusBtn.connect('clicked', () => this._stepVolume(1));

        this._volEntry = new St.Entry({
            text: '--%',
            can_focus: true,
            y_align: Clutter.ActorAlign.CENTER,
            style_class: 'partybox-pct-entry',
        });
        this._volEntry.clutter_text.connect('key-focus-in', () => {
            this._volEntry.text = this._volEntry.text.replace(/[^0-9]/g, '');
            this._volEntry.clutter_text.set_selection(0, -1);
        });
        this._volEntry.clutter_text.connect('activate', () => this._commitVolEntry());
        this._volEntry.clutter_text.connect('key-focus-out', () => this._commitVolEntry());

        volCard.add_child(this._muteBtn);
        volCard.add_child(this._slider);
        volCard.add_child(volMinusBtn);
        volCard.add_child(volPlusBtn);
        volCard.add_child(this._volEntry);
        container.add_child(volCard);

        // Media controls row (3 equal-width buttons)
        const mediaRow = new St.BoxLayout({
            style_class: 'partybox-media-row',
            x_expand: true,
        });

        const prevBtn = new St.Button({
            child: new St.Icon({icon_name: 'media-skip-backward-symbolic', icon_size: 16}),
            style_class: 'partybox-media-btn',
            x_expand: true,
        });
        prevBtn.connect('clicked', () => this._sendCommand('POST', '/media', {action: 'prev'}));

        this._playPauseIcon = new St.Icon({icon_name: 'media-playback-start-symbolic', icon_size: 16});
        const playPauseBtn = new St.Button({
            child: this._playPauseIcon,
            style_class: 'partybox-media-btn partybox-media-btn-primary',
            x_expand: true,
        });
        playPauseBtn.connect('clicked', () => this._sendCommand('POST', '/media', {action: 'toggle'}));

        const nextBtn = new St.Button({
            child: new St.Icon({icon_name: 'media-skip-forward-symbolic', icon_size: 16}),
            style_class: 'partybox-media-btn',
            x_expand: true,
        });
        nextBtn.connect('clicked', () => this._sendCommand('POST', '/media', {action: 'next'}));

        mediaRow.add_child(prevBtn);
        mediaRow.add_child(playPauseBtn);
        mediaRow.add_child(nextBtn);
        container.add_child(mediaRow);

        this._trackLabel = new St.Label({
            text: '',
            style_class: 'partybox-track-label',
            visible: false,
            x_align: Clutter.ActorAlign.CENTER,
        });
        this._trackLabel.clutter_text.ellipsize = Pango.EllipsizeMode.END;
        container.add_child(this._trackLabel);

        // Settings card (direct switches + startup volume slider)
        const settingsCard = new St.BoxLayout({
            orientation: Clutter.Orientation.VERTICAL,
            style_class: 'partybox-card partybox-settings-card',
            x_expand: true,
        });

        this._keepAwakeSwitch = new PopupMenu.Switch(false);
        this._keepAwakeSwitch.reactive = false;
        settingsCard.add_child(this._makeSwitchRow(this._str.keepAwake, this._keepAwakeSwitch, nextState => {
            this._sendCommand('POST', '/settings', {keep_awake: nextState});
        }));

        this._startupSwitch = new PopupMenu.Switch(false);
        this._startupSwitch.reactive = false;
        settingsCard.add_child(this._makeSwitchRow(this._str.startupVolumeOnConnect, this._startupSwitch, nextState => {
            this._sendCommand('POST', '/settings', {startup_volume_enabled: nextState});
        }));

        const startupVolRow = new St.BoxLayout({
            style_class: 'partybox-startup-slider-row',
            x_expand: true,
        });

        this._startupSlider = new Slider.Slider(22 / VOLUME_MAX);
        this._startupSlider.add_style_class_name('partybox-slider');
        this._startupSlider.x_expand = true;
        this._startupSlider.connect('notify::value', () => {
            if (this._updatingStartupControls)
                return;
            const level = Math.round(this._startupSlider.value * VOLUME_MAX);
            const pct = Math.round((level / VOLUME_MAX) * 100);
            if (!this._startupVolEntry.clutter_text.has_key_focus())
                this._startupVolEntry.text = `${pct}%`;
            this._scheduleStartupVolumeSend(pct);
        });

        const svMinusBtn = new St.Button({
            label: '-',
            style_class: 'partybox-step-btn',
            y_align: Clutter.ActorAlign.CENTER,
        });
        svMinusBtn.connect('clicked', () => this._stepStartupVolume(-1));

        const svPlusBtn = new St.Button({
            label: '+',
            style_class: 'partybox-step-btn',
            y_align: Clutter.ActorAlign.CENTER,
        });
        svPlusBtn.connect('clicked', () => this._stepStartupVolume(1));

        this._startupVolEntry = new St.Entry({
            text: '69%',
            can_focus: true,
            y_align: Clutter.ActorAlign.CENTER,
            style_class: 'partybox-pct-entry partybox-pct-entry-muted',
        });
        this._startupVolEntry.clutter_text.connect('key-focus-in', () => {
            this._startupVolEntry.text = this._startupVolEntry.text.replace(/[^0-9]/g, '');
            this._startupVolEntry.clutter_text.set_selection(0, -1);
        });
        this._startupVolEntry.clutter_text.connect('activate', () => this._commitStartupVolEntry());
        this._startupVolEntry.clutter_text.connect('key-focus-out', () => this._commitStartupVolEntry());

        startupVolRow.add_child(this._startupSlider);
        startupVolRow.add_child(svMinusBtn);
        startupVolRow.add_child(svPlusBtn);
        startupVolRow.add_child(this._startupVolEntry);
        settingsCard.add_child(startupVolRow);

        container.add_child(settingsCard);

        // Error label (hidden unless needed)
        this._errorLabel = new St.Label({
            text: '',
            style_class: 'partybox-error-label',
            visible: false,
        });
        this._errorLabel.clutter_text.line_wrap = true;
        this._errorLabel.clutter_text.line_wrap_mode = Pango.WrapMode.WORD_CHAR;
        container.add_child(this._errorLabel);

        rootItem.add_child(container);
        this.menu.addMenuItem(rootItem);
    }

    _makeSwitchRow(labelText, switchWidget, onToggle) {
        const rowBox = new St.BoxLayout({
            style_class: 'partybox-switch-row-box',
            x_expand: true,
        });
        const lbl = new St.Label({
            text: labelText,
            style_class: 'partybox-switch-label',
            x_expand: true,
            x_align: Clutter.ActorAlign.START,
            y_align: Clutter.ActorAlign.CENTER,
        });
        switchWidget.y_align = Clutter.ActorAlign.CENTER;
        rowBox.add_child(lbl);
        rowBox.add_child(switchWidget);

        const btn = new St.Button({
            child: rowBox,
            style_class: 'partybox-switch-row',
            x_expand: true,
        });
        btn.connect('clicked', () => {
            if (this._updatingStartupControls || this._powerBusy)
                return;
            const nextState = !switchWidget.state;
            switchWidget.state = nextState;
            onToggle(nextState);
        });
        return btn;
    }

    _parsePercent(raw) {
        const digits = (raw || '').replace(/[^0-9]/g, '');
        if (!digits)
            return null;
        return Math.max(0, Math.min(100, parseInt(digits, 10)));
    }

    _stepVolume(delta) {
        if (this._powerBusy)
            return;
        const curLevel = Math.round(this._slider.value * VOLUME_MAX);
        const newLevel = Math.max(0, Math.min(VOLUME_MAX, curLevel + delta));
        this._updatingSlider = true;
        this._slider.value = newLevel / VOLUME_MAX;
        this._updatingSlider = false;
        this._volEntry.text = `${Math.round((newLevel / VOLUME_MAX) * 100)}%`;
        this._sendCommand('POST', '/volume', {level: newLevel});
    }

    _commitVolEntry() {
        if (this._powerBusy)
            return;
        const pct = this._parsePercent(this._volEntry.text);
        if (pct === null) {
            if (this._state && this._state.connected && this._state.volume !== null && this._state.volume !== undefined) {
                const curPct = this._state.volume_percent ?? Math.round((this._state.volume / VOLUME_MAX) * 100);
                this._volEntry.text = `${curPct}%`;
            } else {
                this._volEntry.text = '--%';
            }
            return;
        }
        const level = Math.round((pct / 100) * VOLUME_MAX);
        const snappedPct = Math.round((level / VOLUME_MAX) * 100);
        this._updatingSlider = true;
        this._slider.value = level / VOLUME_MAX;
        this._updatingSlider = false;
        this._volEntry.text = `${snappedPct}%`;
        this._sendCommand('POST', '/volume', {level});
    }

    _stepStartupVolume(delta) {
        if (this._powerBusy)
            return;
        const curLevel = Math.round(this._startupSlider.value * VOLUME_MAX);
        const newLevel = Math.max(0, Math.min(VOLUME_MAX, curLevel + delta));
        const pct = Math.round((newLevel / VOLUME_MAX) * 100);
        this._updatingStartupControls = true;
        this._startupSlider.value = newLevel / VOLUME_MAX;
        this._startupVolEntry.text = `${pct}%`;
        this._updatingStartupControls = false;
        this._sendCommand('POST', '/settings', {startup_volume_percent: pct});
    }

    _commitStartupVolEntry() {
        if (this._powerBusy)
            return;
        const pct = this._parsePercent(this._startupVolEntry.text);
        if (pct === null) {
            const curPct = this._state?.startup_volume_percent ?? 69;
            this._startupVolEntry.text = `${curPct}%`;
            return;
        }
        const level = Math.round((pct / 100) * VOLUME_MAX);
        const snappedPct = Math.round((level / VOLUME_MAX) * 100);
        this._updatingStartupControls = true;
        this._startupSlider.value = level / VOLUME_MAX;
        this._startupVolEntry.text = `${snappedPct}%`;
        this._updatingStartupControls = false;
        this._sendCommand('POST', '/settings', {startup_volume_percent: snappedPct});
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
        if (this._powerBusy)
            return;
        this._request('GET', '/status', null, (err, data) => {
            if (this._powerBusy)
                return;
            if (err || !data) {
                this._showDaemonOffline();
                return;
            }
            this._applyState(data.state, data.ok ? null : data.error);
        });
    }

    _sendCommand(method, path, payload = null) {
        if (this._powerBusy)
            return;
        this._busy = true;
        this._subtitleLabel.remove_style_class_name('partybox-subtitle-connected');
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
        this._subtitleLabel.remove_style_class_name('partybox-subtitle-connected');
        this._subtitleLabel.text = this._str.daemonOffline;
        this._errorLabel.text = this._str.daemonOfflineHint;
        this._errorLabel.visible = true;
    }

    _applyState(state, errorText = null) {
        if (!state)
            return;
        this._state = state;
        this._titleLabel.text = state.speaker_name || 'JBL PartyBox Stage 320';

        if (state.connected) {
            this._panelIcon.remove_style_class_name('partybox-panel-disconnected');
            this._subtitleLabel.add_style_class_name('partybox-subtitle-connected');
            if (state.battery !== null && state.battery !== undefined) {
                this._subtitleLabel.text = this._str.connectedWith(
                    this._str.batteryPct(state.battery, state.charging)
                );
            } else if (state.charging) {
                this._subtitleLabel.text = this._str.connectedWith(this._str.onAcPower);
            } else {
                this._subtitleLabel.text = this._str.connected;
            }

            if (state.mute) {
                this._panelIcon.gicon = this._jblMutedIcon;
                this._muteIcon.icon_name = 'audio-volume-muted-symbolic';
                this._muteBtn.add_style_class_name('partybox-mute-btn-muted');
                this._panelLabel.text = this._str.muted;
            } else {
                this._panelIcon.gicon = this._jblIcon;
                this._muteIcon.icon_name = 'audio-volume-high-symbolic';
                this._muteBtn.remove_style_class_name('partybox-mute-btn-muted');
                this._panelLabel.text = state.volume_percent !== null && state.volume_percent !== undefined
                    ? `${state.volume_percent}%`
                    : '';
            }

            if (state.volume !== null && state.volume !== undefined) {
                this._updatingSlider = true;
                this._slider.value = state.volume / (state.volume_max || VOLUME_MAX);
                this._updatingSlider = false;
                if (!this._volEntry.clutter_text.has_key_focus())
                    this._volEntry.text = `${state.volume_percent ?? Math.round((state.volume / VOLUME_MAX) * 100)}%`;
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
            this._muteBtn.remove_style_class_name('partybox-mute-btn-muted');
            this._muteIcon.icon_name = 'audio-volume-high-symbolic';
            this._playPauseIcon.icon_name = 'media-playback-start-symbolic';
            this._panelLabel.text = '';
            this._subtitleLabel.remove_style_class_name('partybox-subtitle-connected');
            this._subtitleLabel.text = this._str.standbyDisconnected;
            if (!this._volEntry.clutter_text.has_key_focus())
                this._volEntry.text = '--%';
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
            this._errorLabel.visible = true;
        } else {
            this._errorLabel.visible = false;
        }

        if (
            state.startup_volume_enabled !== undefined ||
            state.startup_volume_percent !== undefined ||
            state.keep_awake !== undefined
        ) {
            const enabled = Boolean(state.startup_volume_enabled);
            const rawPct = state.startup_volume_percent ?? 69;
            const svLevel = Math.round((rawPct / 100) * VOLUME_MAX);
            const pct = Math.round((svLevel / VOLUME_MAX) * 100);
            this._updatingStartupControls = true;
            this._keepAwakeSwitch.state = Boolean(state.keep_awake);
            this._startupSwitch.state = enabled;
            this._startupSlider.value = svLevel / VOLUME_MAX;
            if (!this._startupVolEntry.clutter_text.has_key_focus())
                this._startupVolEntry.text = `${pct}%`;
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
