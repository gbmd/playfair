# Limitations

- **Other Play-Fi services.** Streams started from the Play-Fi app (Tidal,
  Qobuz, radio and so on) are shown from the speaker's broadcast using a
  generic rule, but none has been tested yet, because they need
  subscriptions.
  If one shows nothing, download the diagnostics while it plays (the `playfi`
  block shows what the speaker reports) and open an issue.
- **The first preset** on a speaker has to be saved from its button; the
  speaker refuses writes to an empty store. A speaker without preset buttons
  can therefore never hold presets. Presets can only hold Spotify.
- **Preset volume is not the app's.** The integration links the speakers
  saved with a preset when it plays, but it does not reproduce the per-preset
  volume attenuation the Play-Fi app applies; every linked speaker is set to
  the leader's current volume.
- **Members show the leader's now-playing.** A linked member plays the
  leader's stream and its own announce carries no track data, so the member's
  media player shows the leader's track, artist, album, cover and state when
  the leader is set up here. Its volume and mute stay its own, and its
  transport controls act on the leader.
- **A member's shuffle and repeat state is not shown.** The leader's announce
  does not advertise those toggles for a Spotify Connect session, so the
  member entity has no shuffle or repeat state to read. The commands still
  work; they go to the leader.
- **Zones**, **input switching** and **EQ** are not supported. Sharing a
  line-in to other speakers may be possible, see
  [Control queries](PLAYFI_QUERIES.md#audio-settings).
- **Shuffle and repeat** for Spotify Connect and other Play-Fi services only
  appear when the speaker advertises those controls for the session.
- **UPnP volume** on this firmware is a per-session DLNA value that the speaker
  may ignore. Volume and mute therefore go through Cast whenever it is
  connected. Without Cast, the volume is set over Play-Fi, and UPnP is the last
  resort.
