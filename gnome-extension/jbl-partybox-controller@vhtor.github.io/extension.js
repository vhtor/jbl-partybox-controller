// SPDX-License-Identifier: GPL-3.0-or-later

import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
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

export default class PartyBoxExtension extends Extension {
    enable() {
        this._session = new Soup.Session({timeout: 15});
        this._state = null;
        this._updatingSlider = false;
        this._updatingStartupControls = false;
        this._volumeDebounceId = null;
        this._startupVolDebounceId = null;
        this._pollId = null;
        this._busy = false;

        this._indicator = new PanelMenu.Button(0.0, this.metadata.name, false);

        this._jblIcon = Gio.icon_new_for_string(`${this.path}/icons/jbl-partybox.svg`);
        this._jblMutedIcon = Gio.icon_new_for_string(`${this.path}/icons/jbl-partybox-muted.svg`);

        // Panel icon + compact label
        this._panelBox = new St.BoxLayout({style_class: 'partybox-panel-box'});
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
        this._panelBox.add_child(this._panelIcon);
        this._panelBox.add_child(this._panelLabel);
        this._indicator.add_child(this._panelBox);

        this._buildMenu();

        this._menuOpenChangedId = this._indicator.menu.connect('open-state-changed', (_menu, isOpen) => {
            if (isOpen) {
                this._fetchStatus();
                this._restartPolling(2000);
            } else {
                this._restartPolling(6000);
            }
        });

        Main.panel.addToStatusArea(this.uuid, this._indicator);

        this._fetchStatus();
        this._restartPolling(6000);
    }

    disable() {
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
        if (this._session) {
            this._session.abort();
            this._session = null;
        }
        if (this._indicator) {
            if (this._menuOpenChangedId) {
                this._indicator.menu.disconnect(this._menuOpenChangedId);
                this._menuOpenChangedId = null;
            }
            this._indicator.destroy();
            this._indicator = null;
        }
        this._jblIcon = null;
        this._jblMutedIcon = null;
        this._state = null;
        this._panelBox = null;
        this._panelIcon = null;
        this._panelLabel = null;
        this._titleLabel = null;
        this._subtitleLabel = null;
        this._powerOnBtn = null;
        this._powerOffBtn = null;
        this._muteIcon = null;
        this._muteBtn = null;
        this._slider = null;
        this._volLabel = null;
        this._playPauseIcon = null;
        this._playPauseBtn = null;
        this._trackLabel = null;
        this._errorItem = null;
        this._errorLabel = null;
        this._startupSubMenu = null;
        this._startupSwitch = null;
        this._startupSlider = null;
        this._startupVolLabel = null;
        this._keepAwakeSwitch = null;
    }

    _buildMenu() {
        const menu = this._indicator.menu;

        // Header: speaker name + status/battery
        const headerItem = new PopupMenu.PopupBaseMenuItem({reactive: false, can_focus: false});
        const headerBox = new St.BoxLayout({
            orientation: Clutter.Orientation.VERTICAL,
            style_class: 'partybox-header-box',
        });
        this._titleLabel = new St.Label({text: 'JBL PartyBox Stage 320', style_class: 'partybox-title'});
        this._subtitleLabel = new St.Label({text: 'Verificando daemon...', style_class: 'partybox-subtitle'});
        headerBox.add_child(this._titleLabel);
        headerBox.add_child(this._subtitleLabel);
        headerItem.add_child(headerBox);
        menu.addMenuItem(headerItem);

        // Power row: Ligar / Desligar
        const powerItem = new PopupMenu.PopupBaseMenuItem({reactive: false, can_focus: false});
        const powerRow = new St.BoxLayout({style_class: 'partybox-button-row', x_expand: true});

        this._powerOnBtn = new St.Button({
            label: 'Ligar',
            style_class: 'partybox-btn partybox-btn-on',
            x_expand: true,
        });
        this._powerOnBtn.connect('clicked', () => this._sendCommand('POST', '/power/on'));

        this._powerOffBtn = new St.Button({
            label: 'Desligar',
            style_class: 'partybox-btn partybox-btn-off',
            x_expand: true,
        });
        this._powerOffBtn.connect('clicked', () => this._sendCommand('POST', '/power/off'));

        powerRow.add_child(this._powerOnBtn);
        powerRow.add_child(this._powerOffBtn);
        powerItem.add_child(powerRow);
        menu.addMenuItem(powerItem);

        menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        // Volume slider + mute toggle
        const volItem = new PopupMenu.PopupBaseMenuItem({reactive: false, can_focus: false});
        const volRow = new St.BoxLayout({style_class: 'partybox-volume-row', x_expand: true});

        this._muteIcon = new St.Icon({icon_name: 'audio-volume-high-symbolic', icon_size: 16});
        this._muteBtn = new St.Button({
            child: this._muteIcon,
            style_class: 'partybox-mute-btn',
            y_align: Clutter.ActorAlign.CENTER,
        });
        this._muteBtn.connect('clicked', () => this._sendCommand('POST', '/mute', {}));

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

        volRow.add_child(this._muteBtn);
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
        this._playPauseBtn = new St.Button({
            child: this._playPauseIcon,
            style_class: 'partybox-media-btn',
        });
        this._playPauseBtn.connect('clicked', () => this._sendCommand('POST', '/media', {action: 'toggle'}));

        const nextBtn = new St.Button({
            child: new St.Icon({icon_name: 'media-skip-forward-symbolic', icon_size: 16}),
            style_class: 'partybox-media-btn',
        });
        nextBtn.connect('clicked', () => this._sendCommand('POST', '/media', {action: 'next'}));

        mediaRow.add_child(prevBtn);
        mediaRow.add_child(this._playPauseBtn);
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
        this._errorItem.add_child(this._errorLabel);
        menu.addMenuItem(this._errorItem);

        menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        // Keep-awake toggle (audio pulse every 15m + BLE auto-wake)
        this._keepAwakeSwitch = new PopupMenu.PopupSwitchMenuItem('Manter ligada', false);
        this._keepAwakeSwitch.connect('toggled', (_item, state) => {
            if (this._updatingStartupControls)
                return;
            this._sendCommand('POST', '/settings', {keep_awake: state});
        });
        menu.addMenuItem(this._keepAwakeSwitch);

        // Startup volume submenu (applied whenever the speaker connects)
        this._startupSubMenu = new PopupMenu.PopupSubMenuMenuItem('Volume inicial · Desativado');

        this._startupSwitch = new PopupMenu.PopupSwitchMenuItem('Aplicar ao conectar', false);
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
        const refreshItem = new PopupMenu.PopupMenuItem('Atualizar / Reconectar');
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
        this._subtitleLabel.text = 'Enviando comando...';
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
        this._subtitleLabel.text = 'Serviço local desligado';
        this._errorLabel.text = 'Inicie o partybox-daemon (systemd --user start partybox-daemon).';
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
                ? `Bateria ${state.battery}%${state.charging ? ' ⚡' : ''}`
                : (state.charging ? 'Na tomada ⚡' : 'Conectada');
            this._subtitleLabel.text = `Conectada · ${batStr}`;

            if (state.mute) {
                this._panelIcon.gicon = this._jblMutedIcon;
                this._muteIcon.icon_name = 'audio-volume-muted-symbolic';
                this._panelLabel.text = 'Mudo';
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
            this._subtitleLabel.text = 'Standby / Desconectada';
            this._volLabel.text = '--%';
            this._trackLabel.visible = false;
        }

        const errMsg = errorText || state.last_error;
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
                ? `Volume inicial · ${pct}%`
                : 'Volume inicial · Desativado';
            this._updatingStartupControls = false;
        }
    }
}
