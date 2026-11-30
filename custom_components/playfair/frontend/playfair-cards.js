/**
 * Lovelace cards for Play-Fi speakers, served by the integration.
 *
 *   custom:playfair-player-card  cover art, transport, progress and volume
 *   custom:playfair-mini-card    compact now playing and volume
 *   custom:playfair-status-card  source, connections and firmware
 *   custom:playfair-presets-card the presets (favourites) stored on the speaker
 *
 * Titles, artists and source names come from unauthenticated LAN traffic, so
 * dynamic values are only ever written with textContent and DOM properties.
 * Never build markup from them.
 */

const PLATFORM = "playfair";

// MediaPlayerEntityFeature values.
const FEATURE = {
  PAUSE: 1,
  SEEK: 2,
  VOLUME_SET: 4,
  VOLUME_MUTE: 8,
  PREVIOUS: 16,
  NEXT: 32,
  VOLUME_STEP: 1024,
  STOP: 4096,
  PLAY: 16384,
  SHUFFLE: 32768,
  REPEAT: 262144,
};

const NEXT_REPEAT = { off: "all", all: "one", one: "off" };
// How long a set volume wins over state updates that predate the command.
const VOLUME_HOLD_MS = 2000;

const BASE_STYLE = `
  :host { display: block; }
  ha-card { overflow: hidden; height: 100%; box-sizing: border-box; }
  [hidden] { display: none !important; }
  button {
    display: inline-flex; align-items: center; justify-content: center;
    box-sizing: border-box; width: 44px; height: 44px; flex: none; padding: 0;
    border: none; border-radius: 50%; background: none;
    color: inherit; cursor: pointer; --mdc-icon-size: 24px;
  }
  button:hover:not(:disabled) { background: rgba(127, 127, 127, 0.16); }
  button:focus-visible, input:focus-visible {
    outline: 2px solid var(--primary-color); outline-offset: 2px;
  }
  button:disabled { opacity: 0.38; cursor: default; }
  button.active { color: var(--primary-color); }
  input[type="range"] {
    flex: 1; min-width: 0; margin: 0; cursor: pointer;
    accent-color: var(--primary-color);
  }
  input[type="range"]:disabled { cursor: default; opacity: 0.5; }
  .volume {
    display: flex; align-items: center; gap: 4px; padding: 4px 8px;
    color: var(--primary-text-color);
  }
  .volume .level {
    width: 44px; flex: none; text-align: right;
    font-variant-numeric: tabular-nums;
  }
  .missing { padding: 16px; color: var(--secondary-text-color); }
  .ellipsis { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
`;

const VOLUME_TEMPLATE = `
  <div class="volume">
    <button data-action="mute" class="mute" aria-label="Mute">
      <ha-icon icon="mdi:volume-high"></ha-icon>
    </button>
    <button data-action="volume-down" class="step" aria-label="Volume down">
      <ha-icon icon="mdi:minus"></ha-icon>
    </button>
    <input class="volume-slider" type="range" min="0" max="100" step="1"
           aria-label="Volume">
    <button data-action="volume-up" class="step" aria-label="Volume up">
      <ha-icon icon="mdi:plus"></ha-icon>
    </button>
    <span class="level"></span>
  </div>
`;

const speakers = (count) => `${count} speaker${count === 1 ? "" : "s"}`;

const formatTime = (value) => {
  const total = Math.max(0, Math.floor(value || 0));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = String(total % 60).padStart(2, "0");
  return hours
    ? `${hours}:${String(minutes).padStart(2, "0")}:${seconds}`
    : `${minutes}:${seconds}`;
};

const currentPosition = (state) => {
  const { media_position: position, media_duration: duration } =
    state.attributes;
  if (position == null) return null;
  let value = position;
  const updated = state.attributes.media_position_updated_at;
  if (state.state === "playing" && updated) {
    value += (Date.now() - new Date(updated).getTime()) / 1000;
  }
  return duration ? Math.min(value, duration) : value;
};

const findSpeaker = (hass) =>
  Object.values(hass.entities || {}).find(
    (entry) =>
      entry.platform === PLATFORM && entry.entity_id.startsWith("media_player.")
  )?.entity_id;

// A readable backdrop for the artwork: its darkened average colour, with black
// or white text picked by luminance so the text always contrasts.
const artworkColors = (image) => {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 16;
  const context = canvas.getContext("2d", { willReadFrequently: true });
  context.drawImage(image, 0, 0, 16, 16);
  const { data } = context.getImageData(0, 0, 16, 16);
  let [red, green, blue] = [0, 0, 0];
  for (let i = 0; i < data.length; i += 4) {
    red += data[i];
    green += data[i + 1];
    blue += data[i + 2];
  }
  const scale = 0.75 / (data.length / 4);
  [red, green, blue] = [red, green, blue].map((c) => Math.round(c * scale));
  const luminance = (0.299 * red + 0.587 * green + 0.114 * blue) / 255;
  return {
    background: `rgb(${red}, ${green}, ${blue})`,
    foreground: luminance > 0.5 ? "#000" : "#fff",
  };
};

class PlayfairCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._volumeHeld = 0;
    this._volumeDragging = false;
    this._seeking = false;
  }

  static getStubConfig(hass) {
    return { entity: findSpeaker(hass) || "" };
  }

  static get _schema() {
    return [
      {
        name: "entity",
        required: true,
        selector: { entity: { domain: "media_player", integration: PLATFORM } },
      },
      { name: "name", selector: { text: {} } },
    ];
  }

  static getConfigForm() {
    const labels = {
      entity: "Speaker",
      name: "Name (optional)",
      show_volume: "Show volume",
      show_progress: "Show progress",
    };
    return {
      schema: this._schema,
      computeLabel: (schema) => labels[schema.name],
    };
  }

  setConfig(config) {
    if (!config.entity || !config.entity.startsWith("media_player.")) {
      throw new Error("Choose a media_player entity");
    }
    this._config = config;
    this._build();
    this._update();
  }

  set hass(hass) {
    const previous = this._hass;
    this._hass = hass;
    if (
      !previous ||
      previous.locale !== hass.locale ||
      this._watched().some((id) => previous.states[id] !== hass.states[id])
    ) {
      this._update();
    }
  }

  connectedCallback() {
    this._timer = setInterval(() => this._tick(), 1000);
  }

  disconnectedCallback() {
    clearInterval(this._timer);
  }

  get _state() {
    return this._hass?.states[this._config?.entity];
  }

  get _name() {
    return (
      this._config.name ||
      this._state?.attributes.friendly_name ||
      this._config.entity
    );
  }

  _supports(feature) {
    return Boolean((this._state?.attributes.supported_features || 0) & feature);
  }

  _watched() {
    return [this._config?.entity];
  }

  _tick() {}

  // The speaker's other entities, found by translation key so that renames
  // don't break the card.
  _related() {
    const related = {};
    const entities = this._hass?.entities || {};
    const deviceId = entities[this._config?.entity]?.device_id;
    if (!deviceId) return related;
    for (const entry of Object.values(entities)) {
      if (entry.device_id === deviceId && entry.platform === PLATFORM) {
        related[entry.translation_key] = entry.entity_id;
      }
    }
    return related;
  }

  _watchedRelated() {
    return [this._config?.entity, ...Object.values(this._related())];
  }

  _$(selector) {
    return this.shadowRoot.querySelector(selector);
  }

  _render(style, body) {
    this.shadowRoot.innerHTML = `
      <style>${BASE_STYLE}${style}</style>
      <ha-card>
        <div class="content">${body}</div>
        <div class="missing" hidden></div>
      </ha-card>`;
    this.shadowRoot.addEventListener("click", (event) => {
      const control = event.target.closest("[data-action]");
      if (control && !control.disabled) this._action(control);
    });
    const slider = this._$(".volume-slider");
    if (slider) {
      slider.addEventListener("pointerdown", () => {
        this._volumeDragging = true;
      });
      slider.addEventListener("input", () => {
        this._volumeDragging = true;
        this._$(".level").textContent = `${slider.value} %`;
      });
      slider.addEventListener("change", () => {
        this._volumeDragging = false;
        this._volumeHeld = Date.now() + VOLUME_HOLD_MS;
        this._call("volume_set", { volume_level: slider.value / 100 });
      });
    }
  }

  // Shows the message instead of the card body. Returns the state when usable.
  _showState() {
    const state = this._state;
    const missing = this._$(".missing");
    missing.hidden = Boolean(state);
    this._$(".content").hidden = !state;
    if (!state) missing.textContent = `Entity not found: ${this._config.entity}`;
    return state;
  }

  _action(control) {
    const state = this._state;
    switch (control.dataset.action) {
      case "play-pause":
        if (state.state !== "playing") this._call("media_play");
        else if (this._supports(FEATURE.PAUSE)) this._call("media_pause");
        else this._call("media_stop");
        break;
      case "previous":
        this._call("media_previous_track");
        break;
      case "next":
        this._call("media_next_track");
        break;
      case "shuffle":
        this._call("shuffle_set", { shuffle: !state.attributes.shuffle });
        break;
      case "repeat":
        this._call("repeat_set", {
          repeat: NEXT_REPEAT[state.attributes.repeat] || "all",
        });
        break;
      case "mute":
        this._call("volume_mute", {
          is_volume_muted: !state.attributes.is_volume_muted,
        });
        break;
      case "volume-up":
        this._call("volume_up");
        break;
      case "volume-down":
        this._call("volume_down");
        break;
      case "more-info":
        this._moreInfo(control.dataset.entity || this._config.entity);
        break;
    }
  }

  _moreInfo(entityId) {
    this.dispatchEvent(
      new CustomEvent("hass-more-info", {
        bubbles: true,
        composed: true,
        detail: { entityId },
      })
    );
  }

  async _call(service, data = {}) {
    try {
      await this._hass.callService("media_player", service, {
        entity_id: this._config.entity,
        ...data,
      });
    } catch (err) {
      this.dispatchEvent(
        new CustomEvent("hass-notification", {
          bubbles: true,
          composed: true,
          detail: { message: err?.message || `${service} failed` },
        })
      );
    }
  }

  _setControl(selector, visible, enabled) {
    const control = this._$(selector);
    control.hidden = !visible;
    control.disabled = !enabled;
    return control;
  }

  _updatePlayPause(usable) {
    const playing = this._state.state === "playing";
    const canStop = this._supports(FEATURE.PAUSE) || this._supports(FEATURE.STOP);
    const visible = playing ? canStop : this._supports(FEATURE.PLAY);
    const control = this._setControl(".play-pause", visible, usable);
    const pauses = this._supports(FEATURE.PAUSE);
    const label = !playing ? "Play" : pauses ? "Pause" : "Stop";
    control.setAttribute("aria-label", label);
    control
      .querySelector("ha-icon")
      .setAttribute("icon", `mdi:${label.toLowerCase()}`);
  }

  _updateVolume(usable) {
    const row = this._$(".volume");
    const { volume_level: level, is_volume_muted: muted } =
      this._state.attributes;
    const canSet = this._supports(FEATURE.VOLUME_SET);
    const canStep = this._supports(FEATURE.VOLUME_STEP);
    const canMute = this._supports(FEATURE.VOLUME_MUTE);
    row.hidden =
      this._config.show_volume === false || !(canSet || canStep || canMute);
    this._setControl(".mute", canMute, usable)
      .querySelector("ha-icon")
      .setAttribute("icon", muted ? "mdi:volume-off" : "mdi:volume-high");
    this._$(".mute").setAttribute("aria-label", muted ? "Unmute" : "Mute");
    this.shadowRoot.querySelectorAll(".volume .step").forEach((control) => {
      control.hidden = !canStep;
      control.disabled = !usable;
    });
    const slider = this._$(".volume-slider");
    slider.hidden = !canSet;
    slider.disabled = !usable || level == null;
    if (this._volumeDragging || Date.now() < this._volumeHeld) return;
    const percent = level == null ? null : Math.round(level * 100);
    if (percent != null) slider.value = percent;
    this._$(".level").textContent = percent == null ? "—" : `${percent} %`;
  }

  _nowPlaying() {
    const state = this._state;
    return {
      title: state.attributes.media_title || this._hass.formatEntityState(state),
      artist:
        state.attributes.media_artist ||
        state.attributes.media_album_name ||
        "",
    };
  }
}

class PlayfairPlayerCard extends PlayfairCard {
  static get _schema() {
    return [
      ...super._schema,
      { name: "show_volume", default: true, selector: { boolean: {} } },
      { name: "show_progress", default: true, selector: { boolean: {} } },
    ];
  }

  getCardSize() {
    return 5;
  }

  getGridOptions() {
    return { columns: 12, min_columns: 6, rows: "auto" };
  }

  _build() {
    if (this._$(".media")) return;
    this._render(
      `
      .media {
        position: relative; overflow: hidden; min-height: 200px;
        display: flex; flex-direction: column;
        background: var(--art-background, var(--secondary-background-color));
        color: var(--art-foreground, var(--primary-text-color));
        transition: background 0.4s;
      }
      .art {
        position: absolute; inset: 0 0 0 auto; width: 65%; height: 100%;
        object-fit: cover;
        -webkit-mask-image: linear-gradient(to right, transparent, #000 60%);
        mask-image: linear-gradient(to right, transparent, #000 60%);
      }
      .layer {
        position: relative; display: flex; flex-direction: column; flex: 1;
        padding: 8px 16px 12px;
      }
      .has-art .layer { text-shadow: 0 0 6px var(--art-background); }
      .head { display: flex; align-items: center; gap: 8px; min-height: 44px; }
      .head .name { flex: 1; min-width: 0; font-size: 14px; opacity: 0.85; }
      .head .source {
        flex: none; max-width: 40%; padding: 2px 8px; border-radius: 12px;
        font-size: 12px; background: rgba(127, 127, 127, 0.28);
      }
      .title { margin-top: 12px; font-size: 22px; line-height: 1.25; }
      .artist { margin-top: 4px; font-size: 15px; opacity: 0.8; }
      .title, .artist { max-width: 85%; }
      .controls {
        display: flex; align-items: center; gap: 4px;
        margin: auto 0 0 -10px; padding-top: 12px;
      }
      .play-pause { width: 56px; height: 56px; --mdc-icon-size: 40px; }
      .progress {
        display: flex; align-items: center; gap: 8px; margin-top: 4px;
        font-size: 12px; font-variant-numeric: tabular-nums;
      }
      .progress input { accent-color: var(--art-foreground, var(--primary-color)); }
      `,
      `
      <div class="media">
        <img class="art" alt="" hidden>
        <div class="layer">
          <div class="head">
            <span class="name ellipsis"></span>
            <span class="source ellipsis"></span>
            <button data-action="more-info" aria-label="More information">
              <ha-icon icon="mdi:dots-vertical"></ha-icon>
            </button>
          </div>
          <div class="title ellipsis"></div>
          <div class="artist ellipsis"></div>
          <div class="controls">
            <button data-action="shuffle" class="shuffle" aria-label="Shuffle">
              <ha-icon icon="mdi:shuffle"></ha-icon>
            </button>
            <button data-action="previous" class="previous" aria-label="Previous">
              <ha-icon icon="mdi:skip-previous"></ha-icon>
            </button>
            <button data-action="play-pause" class="play-pause">
              <ha-icon icon="mdi:play"></ha-icon>
            </button>
            <button data-action="next" class="next" aria-label="Next">
              <ha-icon icon="mdi:skip-next"></ha-icon>
            </button>
            <button data-action="repeat" class="repeat" aria-label="Repeat">
              <ha-icon icon="mdi:repeat"></ha-icon>
            </button>
          </div>
          <div class="progress">
            <span class="elapsed"></span>
            <input class="seek" type="range" min="0" step="1" aria-label="Seek">
            <span class="duration"></span>
          </div>
        </div>
      </div>
      ${VOLUME_TEMPLATE}
      `
    );
    const art = this._$(".art");
    art.addEventListener("load", () => this._applyArtwork(art));
    art.addEventListener("error", () => this._clearArtwork());
    const seek = this._$(".seek");
    seek.addEventListener("pointerdown", () => {
      this._seeking = true;
    });
    seek.addEventListener("input", () => {
      this._seeking = true;
      this._$(".elapsed").textContent = formatTime(seek.value);
    });
    seek.addEventListener("change", () => {
      this._seeking = false;
      this._call("media_seek", { seek_position: Number(seek.value) });
    });
  }

  _applyArtwork(art) {
    art.hidden = false;
    const media = this._$(".media");
    media.classList.add("has-art");
    try {
      const { background, foreground } = artworkColors(art);
      media.style.setProperty("--art-background", background);
      media.style.setProperty("--art-foreground", foreground);
    } catch {
      // A cross-origin image can't be read; stay on the theme colours.
      this._resetColors();
    }
  }

  _clearArtwork() {
    this._$(".art").hidden = true;
    this._$(".media").classList.remove("has-art");
    this._resetColors();
  }

  _resetColors() {
    const media = this._$(".media");
    media.style.removeProperty("--art-background");
    media.style.removeProperty("--art-foreground");
  }

  _update() {
    if (!this._hass || !this._config) return;
    const state = this._showState();
    if (!state) return;
    const usable = state.state !== "unavailable";
    const { attributes } = state;

    const picture = attributes.entity_picture || null;
    if (picture !== this._picture) {
      this._picture = picture;
      if (picture) this._$(".art").src = this._hass.hassUrl(picture);
      else this._clearArtwork();
    }

    const { title, artist } = this._nowPlaying();
    this._$(".name").textContent = this._name;
    const source = attributes.source || attributes.app_name || "";
    this._$(".source").textContent = source;
    this._$(".source").hidden = !source;
    this._$(".title").textContent = title;
    this._$(".artist").textContent = artist;

    this._updatePlayPause(usable);
    this._setControl(".previous", this._supports(FEATURE.PREVIOUS), usable);
    this._setControl(".next", this._supports(FEATURE.NEXT), usable);
    this._setControl(".shuffle", this._supports(FEATURE.SHUFFLE), usable)
      .classList.toggle("active", attributes.shuffle === true);
    const repeat = this._setControl(
      ".repeat",
      this._supports(FEATURE.REPEAT),
      usable
    );
    repeat.classList.toggle("active", (attributes.repeat || "off") !== "off");
    repeat
      .querySelector("ha-icon")
      .setAttribute(
        "icon",
        attributes.repeat === "one" ? "mdi:repeat-once" : "mdi:repeat"
      );

    this._updateProgress();
    this._updateVolume(usable);
  }

  _updateProgress() {
    const state = this._state;
    if (!state) return;
    const duration = state.attributes.media_duration;
    const position = currentPosition(state);
    const row = this._$(".progress");
    row.hidden =
      this._config.show_progress === false || !duration || position == null;
    if (row.hidden || this._seeking) return;
    const seek = this._$(".seek");
    seek.max = duration;
    seek.value = position;
    seek.disabled =
      state.state === "unavailable" || !this._supports(FEATURE.SEEK);
    this._$(".elapsed").textContent = formatTime(position);
    this._$(".duration").textContent = formatTime(duration);
  }

  _tick() {
    if (this._state?.state === "playing") this._updateProgress();
  }
}

class PlayfairMiniCard extends PlayfairCard {
  static get _schema() {
    return [
      ...super._schema,
      { name: "show_volume", default: true, selector: { boolean: {} } },
    ];
  }

  getCardSize() {
    return 2;
  }

  getGridOptions() {
    return { columns: 6, min_columns: 4, rows: "auto" };
  }

  _build() {
    if (this._$(".row")) return;
    this._render(
      `
      .row { display: flex; align-items: center; gap: 8px; padding: 8px 8px 0; }
      .thumb {
        width: 48px; height: 48px; flex: none; padding: 0; overflow: hidden;
        border-radius: 8px; background: var(--secondary-background-color);
        color: var(--secondary-text-color);
      }
      .thumb img { width: 100%; height: 100%; object-fit: cover; display: block; }
      .text { flex: 1; min-width: 0; }
      .title { font-size: 15px; color: var(--primary-text-color); }
      .artist { font-size: 13px; color: var(--secondary-text-color); }
      .row button:not(.thumb) { color: var(--primary-text-color); }
      .bar { height: 2px; margin: 4px 8px 0; background: var(--divider-color); }
      .bar div { height: 100%; background: var(--primary-color); }
      `,
      `
      <div class="row">
        <button data-action="more-info" class="thumb" aria-label="More information">
          <img alt="" hidden>
          <ha-icon icon="mdi:speaker"></ha-icon>
        </button>
        <div class="text">
          <div class="title ellipsis"></div>
          <div class="artist ellipsis"></div>
        </div>
        <button data-action="play-pause" class="play-pause">
          <ha-icon icon="mdi:play"></ha-icon>
        </button>
        <button data-action="next" class="next" aria-label="Next">
          <ha-icon icon="mdi:skip-next"></ha-icon>
        </button>
      </div>
      <div class="bar" hidden><div></div></div>
      ${VOLUME_TEMPLATE}
      `
    );
    const image = this._$(".thumb img");
    const icon = this._$(".thumb ha-icon");
    image.addEventListener("load", () => {
      image.hidden = false;
      icon.hidden = true;
    });
    image.addEventListener("error", () => this._clearThumb());
  }

  _clearThumb() {
    this._$(".thumb img").hidden = true;
    this._$(".thumb ha-icon").hidden = false;
  }

  _update() {
    if (!this._hass || !this._config) return;
    const state = this._showState();
    if (!state) return;
    const usable = state.state !== "unavailable";

    const picture = state.attributes.entity_picture || null;
    if (picture !== this._picture) {
      this._picture = picture;
      if (picture) this._$(".thumb img").src = this._hass.hassUrl(picture);
      else this._clearThumb();
    }

    const { title, artist } = this._nowPlaying();
    this._$(".title").textContent = title;
    this._$(".artist").textContent = artist || this._name;
    this._updatePlayPause(usable);
    this._setControl(".next", this._supports(FEATURE.NEXT), usable);
    this._updateBar();
    this._updateVolume(usable);
  }

  _updateBar() {
    const state = this._state;
    if (!state) return;
    const duration = state.attributes.media_duration;
    const position = currentPosition(state);
    const bar = this._$(".bar");
    bar.hidden = !duration || position == null;
    if (!bar.hidden) {
      bar.firstElementChild.style.width = `${(position / duration) * 100}%`;
    }
  }

  _tick() {
    if (this._state?.state === "playing") this._updateBar();
  }
}

class PlayfairStatusCard extends PlayfairCard {
  getCardSize() {
    return 4;
  }

  _watched() {
    return this._watchedRelated();
  }

  getGridOptions() {
    return { columns: 6, min_columns: 4, rows: "auto" };
  }


  _build() {
    if (this._$(".rows")) return;
    this._render(
      `
      .header {
        display: flex; align-items: center; gap: 8px; padding: 8px 8px 0 16px;
        color: var(--primary-text-color);
      }
      .header .name { flex: 1; min-width: 0; font-size: 16px; font-weight: 500; }
      .rows { padding: 4px 16px 12px; }
      .status-row {
        display: flex; justify-content: space-between; gap: 16px;
        width: 100%; height: auto; padding: 6px 0; border-radius: 0;
        font: inherit; text-align: left;
      }
      .status-row:hover:not(:disabled) { background: none; }
      .status-row:disabled { opacity: 1; }
      .status-row .label { flex: none; color: var(--secondary-text-color); }
      .status-row .value { min-width: 0; color: var(--primary-text-color); }
      .status-row.alert .value { color: var(--warning-color); font-weight: 500; }
      `,
      `
      <div class="header">
        <span class="name ellipsis"></span>
        <button data-action="more-info" aria-label="More information">
          <ha-icon icon="mdi:dots-vertical"></ha-icon>
        </button>
      </div>
      <div class="rows"></div>
      `
    );
  }

  _rowsData() {
    const state = this._state;
    const { attributes } = state;
    const yesNo = (value) => (value ? "Yes" : "No");
    const rows = [
      { label: "State", value: this._hass.formatEntityState(state) },
      { label: "Source", value: attributes.source || "—" },
    ];
    if (attributes.cast_connected != null) {
      rows.push({
        label: "Cast connected",
        value: yesNo(attributes.cast_connected),
      });
    }
    if (attributes.airplay_session != null) {
      rows.push({
        label: "AirPlay session",
        value: yesNo(attributes.airplay_session),
      });
    }
    const related = this._related();
    const addEntity = (key, label, alert) => {
      const entity = this._hass.states[related[key]];
      if (!entity) return;
      rows.push({
        label,
        value: this._hass.formatEntityState(entity),
        entity: entity.entity_id,
        alert: alert?.(entity),
      });
    };
    addEntity("playfi_session", "Play-Fi session");
    addEntity("presets", "Presets");
    addEntity("playfi_firmware", "Play-Fi firmware");
    addEntity("cast_firmware", "Cast firmware");
    addEntity(
      "update_available",
      "Cast update",
      (entity) => entity.state === "on"
    );
    return rows;
  }

  _update() {
    if (!this._hass || !this._config) return;
    if (!this._showState()) return;
    this._$(".name").textContent = this._name;
    const rows = this._rowsData().map(({ label, value, entity, alert }) => {
      const row = document.createElement("button");
      row.className = "status-row";
      row.classList.toggle("alert", Boolean(alert));
      if (entity) {
        row.dataset.action = "more-info";
        row.dataset.entity = entity;
      } else {
        row.disabled = true;
      }
      const labelEl = document.createElement("span");
      labelEl.className = "label";
      labelEl.textContent = label;
      const valueEl = document.createElement("span");
      valueEl.className = "value ellipsis";
      valueEl.textContent = value;
      row.append(labelEl, valueEl);
      return row;
    });
    this._$(".rows").replaceChildren(...rows);
  }
}

class PlayfairPresetsCard extends PlayfairCard {
  static get _schema() {
    return [
      ...super._schema,
      { name: "show_details", default: true, selector: { boolean: {} } },
      { name: "show_sync", default: true, selector: { boolean: {} } },
      { name: "show_save", default: true, selector: { boolean: {} } },
    ];
  }

  static getConfigForm() {
    const form = super.getConfigForm();
    const compute = form.computeLabel;
    const labels = {
      show_details: "Show service, shuffle and repeat",
      show_sync: "Show 'Copy to all speakers'",
      show_save: "Show 'Save to a button'",
    };
    form.computeLabel = (schema) => labels[schema.name] || compute(schema);
    return form;
  }

  // This integration's other speakers, which a sync copies to.
  _otherSpeakers() {
    return Object.values(this._hass?.entities || {})
      .filter(
        (entry) =>
          entry.platform === PLATFORM &&
          entry.entity_id.startsWith("media_player.") &&
          entry.entity_id !== this._config.entity &&
          this._hass.states[entry.entity_id]?.state !== "unavailable" &&
          // A speaker without preset buttons cannot hold presets.
          this._hass.states[entry.entity_id]?.attributes.preset_buttons !== false
      )
      .map((entry) => entry.entity_id);
  }

  getCardSize() {
    return 3;
  }

  getGridOptions() {
    return { columns: 6, min_columns: 3, rows: "auto" };
  }

  _watched() {
    const watched = this._watchedRelated();
    return this._saveOpen ? [...watched, ...this._spotifyEntities()] : watched;
  }

  // Home Assistant's Spotify accounts, playing first.
  _spotifyEntities() {
    const rank = { playing: 0, paused: 1 };
    return Object.values(this._hass?.entities || {})
      .filter(
        (entry) =>
          entry.platform === "spotify" && entry.entity_id.startsWith("media_player.")
      )
      .map((entry) => entry.entity_id)
      .sort(
        (a, b) =>
          (rank[this._hass.states[a]?.state] ?? 2) -
          (rank[this._hass.states[b]?.state] ?? 2)
      );
  }

  // What Spotify plays now, as the save panel shows it.
  _spotifyNow() {
    for (const id of this._spotifyEntities()) {
      const state = this._hass.states[id];
      if (state?.state !== "playing" && state?.state !== "paused") continue;
      const a = state.attributes;
      if (!a.media_title) continue;
      return {
        from: a.media_playlist || a.media_album_name || a.media_title,
        track: [a.media_title, a.media_artist].filter(Boolean).join(" · "),
      };
    }
    return null;
  }

  _build() {
    if (this._$(".presets")) return;
    this._render(
      `
      .header {
        display: flex; align-items: center; gap: 8px; padding: 8px 8px 0 16px;
        color: var(--primary-text-color);
      }
      .header .name { flex: 1; min-width: 0; font-size: 16px; font-weight: 500; }
      .presets {
        display: grid; grid-template-columns: minmax(0, 1fr); gap: 8px;
        padding: 8px 16px 16px;
      }
      .preset {
        display: flex; align-items: center; gap: 12px;
        width: 100%; height: auto; padding: 8px 12px; border-radius: 12px;
        background: var(--secondary-background-color);
        font: inherit; text-align: left; color: var(--primary-text-color);
      }
      .preset .slot {
        flex: none; width: 28px; height: 28px; border-radius: 50%;
        display: inline-flex; align-items: center; justify-content: center;
        background: var(--primary-color); color: var(--text-primary-color, #fff);
        font-weight: 500; font-variant-numeric: tabular-nums;
      }
      .preset .text { flex: 1; min-width: 0; }
      .preset .title { font-size: 15px; }
      .preset .detail { font-size: 12px; color: var(--secondary-text-color); }
      .empty { padding: 0 16px 16px; color: var(--secondary-text-color); }
      .sync {
        display: flex; width: auto; max-width: calc(100% - 32px);
        height: auto; min-height: 36px; margin: 0 16px 16px;
        padding: 0 16px; gap: 8px; border-radius: 18px;
        border: 1px solid var(--divider-color);
        color: var(--primary-text-color); font: inherit; font-size: 14px;
      }
      .sync.confirm {
        border-color: var(--warning-color); color: var(--warning-color);
      }
      .save {
        display: grid; grid-template-columns: minmax(0, 1fr); gap: 8px;
        margin: 0 16px 16px; padding: 12px;
        border-radius: 12px; border: 1px solid var(--divider-color);
        color: var(--primary-text-color);
      }
      .save .label { font-size: 12px; color: var(--secondary-text-color); }
      .save .now { min-width: 0; }
      .save .now .title { font-size: 15px; }
      .save .now .detail { font-size: 12px; color: var(--secondary-text-color); }
      .save input {
        box-sizing: border-box; width: 100%; min-width: 0; height: 36px;
        padding: 0 12px; border-radius: 8px; font: inherit; font-size: 14px;
        border: 1px solid var(--divider-color);
        background: var(--card-background-color); color: var(--primary-text-color);
      }
      .save .slots { display: flex; gap: 4px; }
      .save .slots button {
        flex: 1; min-width: 0; width: auto; height: 36px; border-radius: 18px;
        border: 1px solid var(--divider-color); font: inherit; font-weight: 500;
      }
      .save .slots button.active {
        background: var(--primary-color); color: var(--text-primary-color, #fff);
        border-color: var(--primary-color);
      }
      .save .buttons {
        display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 8px;
      }
      .save .buttons button {
        width: auto; max-width: 100%; height: auto; min-height: 36px;
        padding: 0 16px; border-radius: 18px; font: inherit; font-size: 14px;
      }
      .save .buttons .confirm {
        background: var(--primary-color); color: var(--text-primary-color, #fff);
      }
      `,
      `
      <div class="header">
        <span class="name ellipsis"></span>
        <button data-action="save-open" class="save-open" aria-label="Save to a button">
          <ha-icon icon="mdi:bookmark-plus-outline"></ha-icon>
        </button>
        <button data-action="more-info" class="info" aria-label="More information">
          <ha-icon icon="mdi:dots-vertical"></ha-icon>
        </button>
      </div>
      <div class="save" hidden>
        <div class="label">Save to a button</div>
        <div class="now">
          <div class="title ellipsis"></div>
          <div class="detail ellipsis"></div>
        </div>
        <input class="save-link" type="url" inputmode="url"
               placeholder="…or paste a Spotify link" aria-label="Spotify link">
        <div class="slots">
          ${[1, 2, 3, 4, 5]
            .map(
              (n) =>
                `<button data-action="save-slot" data-slot="${n}" aria-label="Button ${n}">${n}</button>`
            )
            .join("")}
        </div>
        <div class="buttons">
          <button data-action="save-cancel">Cancel</button>
          <button data-action="save-confirm" class="confirm save-confirm"></button>
        </div>
      </div>
      <div class="presets"></div>
      <div class="empty" hidden></div>
      <button data-action="sync" class="sync" hidden>
        <ha-icon icon="mdi:content-copy"></ha-icon>
        <span class="sync-label"></span>
      </button>
      `
    );
  }

  async _sync(control) {
    const targets = this._otherSpeakers();
    // Copying overwrites slots on every other speaker, so it takes a second
    // tap within a few seconds to confirm.
    if (!this._syncArmed) {
      this._syncArmed = true;
      clearTimeout(this._syncTimer);
      this._syncTimer = setTimeout(() => {
        this._syncArmed = false;
        this._update();
      }, 4000);
      this._update();
      return;
    }
    clearTimeout(this._syncTimer);
    this._syncArmed = false;
    this._syncing = true;
    this._update();
    try {
      await this._hass.callService(PLATFORM, "sync_presets", {
        entity_id: this._config.entity,
        targets,
      });
      this._notify(`Presets copied to ${speakers(targets.length)}`);
    } catch (err) {
      this._notify(err?.message || "Copying the presets failed");
    } finally {
      this._syncing = false;
      this._update();
    }
  }

  _notify(message) {
    this.dispatchEvent(
      new CustomEvent("hass-notification", {
        bubbles: true,
        composed: true,
        detail: { message },
      })
    );
  }

  async _save() {
    const media = this._$(".save-link").value.trim();
    const slot = this._saveSlot;
    const data = { entity_id: this._config.entity, slot };
    if (media) data.media = media;
    this._saving = true;
    this._update();
    try {
      await this._hass.callService(PLATFORM, "save_preset", data);
      this._notify(`Saved to button ${slot}`);
      this._closeSave();
    } catch (err) {
      this._notify(err?.message || "Saving the favourite failed");
    } finally {
      this._saving = false;
      this._update();
    }
  }

  _closeSave() {
    this._saveOpen = false;
    this._saveSlot = null;
    this._$(".save-link").value = "";
  }

  _action(control) {
    switch (control.dataset.action) {
      case "save-open":
        if (this._saveOpen) this._closeSave();
        else this._saveOpen = true;
        this._update();
        return;
      case "save-slot":
        this._saveSlot = Number(control.dataset.slot);
        this._update();
        return;
      case "save-cancel":
        this._closeSave();
        this._update();
        return;
      case "save-confirm":
        this._save();
        return;
    }
    if (control.dataset.action === "sync") {
      this._sync(control);
      return;
    }
    if (control.dataset.action === "preset") {
      this._call("play_media", {
        media_content_type: "preset",
        media_content_id: control.dataset.slot,
      });
      return;
    }
    super._action(control);
  }

  _update() {
    if (!this._hass || !this._config) return;
    const state = this._showState();
    if (!state) return;
    this._$(".name").textContent = this._name;
    const sensorId = this._related().presets;
    const sensor = this._hass.states[sensorId];
    this._$(".info").dataset.entity = sensorId || this._config.entity;
    const presets = sensor?.attributes.presets || [];
    const buttons = state.attributes.preset_buttons !== false;
    const usable =
      state.state !== "unavailable" && sensor && sensor.state !== "unavailable";
    const empty = this._$(".empty");
    empty.hidden = presets.length > 0;
    empty.textContent = !buttons
      ? "This speaker has no preset buttons, so it cannot hold presets."
      : !sensor
        ? "No preset sensor found for this speaker."
        : sensor.state === "unavailable"
          ? "Presets could not be read from the speaker."
          : "No presets stored yet. Play something on the speaker with Spotify " +
            "Connect and hold one of its preset buttons to save the first.";
    const details = this._config.show_details !== false;
    const rows = presets.map((preset) => {
      const row = document.createElement("button");
      row.className = "preset";
      row.dataset.action = "preset";
      row.dataset.slot = String(preset.slot);
      row.disabled = !usable;
      const slot = document.createElement("span");
      slot.className = "slot";
      slot.textContent = String(preset.slot);
      const text = document.createElement("span");
      text.className = "text";
      const title = document.createElement("div");
      title.className = "title ellipsis";
      title.textContent =
        preset.name || preset.album || preset.artist || `Preset ${preset.slot}`;
      text.append(title);
      if (details) {
        const parts = [];
        if (preset.artist && preset.artist !== title.textContent) {
          parts.push(preset.artist);
        }
        if (preset.service) {
          parts.push(
            preset.service === "spotify_media" ? "Spotify" : preset.service
          );
        }
        if (preset.shuffle) parts.push("Shuffle");
        if (preset.repeat) parts.push("Repeat");
        if (parts.length) {
          const detail = document.createElement("div");
          detail.className = "detail ellipsis";
          detail.textContent = parts.join(" · ");
          text.append(detail);
        }
      }
      row.setAttribute("aria-label", `Play ${title.textContent}`);
      const icon = document.createElement("ha-icon");
      icon.setAttribute("icon", "mdi:play");
      row.append(slot, text, icon);
      return row;
    });
    this._$(".presets").replaceChildren(...rows);

    const others = this._otherSpeakers().length;
    const sync = this._$(".sync");
    sync.hidden =
      this._config.show_sync === false ||
      !buttons ||
      !presets.length ||
      others === 0;
    sync.disabled = !usable || this._syncing;
    sync.classList.toggle("confirm", Boolean(this._syncArmed));

    const canSave = this._config.show_save !== false && buttons;
    const opener = this._$(".save-open");
    opener.hidden = !canSave;
    opener.disabled = !usable;
    opener.classList.toggle("active", Boolean(this._saveOpen));
    const panel = this._$(".save");
    panel.hidden = !canSave || !this._saveOpen;
    if (!panel.hidden) {
      const now = this._spotifyNow();
      const link = this._$(".save-link");
      if (!link.dataset.bound) {
        link.dataset.bound = "1";
        link.addEventListener("input", () => this._update());
      }
      const media = link.value.trim();
      this._$(".save .now .title").textContent = media
        ? "The Spotify link below"
        : now
          ? now.from
          : "Nothing is playing on Spotify";
      this._$(".save .now .detail").textContent = media
        ? ""
        : now
          ? `Playing on Spotify: ${now.track}`
          : "Play something, or paste a link from Spotify's Share menu.";
      const names = Object.fromEntries(
        presets.map((p) => [p.slot, p.name || p.album || p.artist || ""])
      );
      for (const button of this.shadowRoot.querySelectorAll(".save .slots button")) {
        const n = Number(button.dataset.slot);
        button.classList.toggle("active", n === this._saveSlot);
        button.title = names[n] ? `Replaces ${names[n]}` : "Empty";
      }
      const confirm = this._$(".save-confirm");
      confirm.disabled = !usable || this._saving || !this._saveSlot || (!media && !now);
      confirm.textContent = this._saving
        ? "Saving…"
        : this._saveSlot
          ? names[this._saveSlot]
            ? `Replace button ${this._saveSlot}`
            : `Save to button ${this._saveSlot}`
          : "Choose a button";
    }
    this._$(".sync-label").textContent = this._syncing
      ? "Copying…"
      : this._syncArmed
        ? `Tap again to overwrite presets on ${speakers(others)}`
        : "Copy to all speakers";
  }
}

const CARDS = [
  [
    "playfair-player-card",
    PlayfairPlayerCard,
    "Playfair player",
    "Cover art, transport controls, progress and volume in one card.",
  ],
  [
    "playfair-mini-card",
    PlayfairMiniCard,
    "Playfair mini player",
    "Compact now playing with play/pause, next and volume.",
  ],
  [
    "playfair-status-card",
    PlayfairStatusCard,
    "Playfair status",
    "Current source, Cast and AirPlay connections, and firmware.",
  ],
  [
    "playfair-presets-card",
    PlayfairPresetsCard,
    "Playfair presets",
    "The presets (favourites) stored on the speaker; tap one to play it.",
  ],
];

window.customCards = window.customCards || [];
for (const [type, element, name, description] of CARDS) {
  if (customElements.get(type)) continue;
  customElements.define(type, element);
  window.customCards.push({ type, name, description, preview: true });
}
