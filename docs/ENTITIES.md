# Entities and features

## Features

| Feature | How it works |
| --- | --- |
| Play media, TTS and the media browser | Cast default media receiver, with DLNA push as fallback |
| Auto discovery | SSDP. The speaker announces itself as a Phorus MediaRenderer |
| Presets (favourites) | The presets stored on the speaker's buttons, as sources, in the media browser, as a sensor and in a dashboard card. Read and played over Play-Fi |
| Multiroom groups | Join and unjoin speakers live with `media_player.join` and `unjoin`, save Play-Fi speaker groups and Spotify groups, create stereo pairs and close a zone. See [Groups](GROUPS.md) |
| Play-Fi settings | Session state (available, paired, linked, updating), Chromecast built-in enabled, and (disabled by default) headphone/line input and crossover |
| Firmware version sensors | Play-Fi firmware and (optional) Chromecast firmware, read from the speaker |
| Firmware update available | Chromecast built-in update flag from the device's setup info |
| Firmware behind | A Repairs notice for a speaker on older Play-Fi firmware than another of your speakers of the same model |
| Speaker health | A Repairs notice when a speaker hasn't answered for 5 minutes, telling a hung speaker (still broadcasting) from one that is off. With a smart plug set in the options, a **Power-cycle** button switches it off for 10 seconds and on again |
| Diagnostics download | Raw UPnP, Cast and Play-Fi state, for troubleshooting |

Tested on a Loewe klang mr3 with Home Assistant 2026.2.3 and 2026.10.4.

## Media player

The integration creates one `media_player` entity, for example
`media_player.loewe_klang_mr3` (the ID follows your speaker's name). Besides the standard media player attributes it
exposes the following:

- `source`: the active input, such as `Chromecast: Spotify`, `DLNA` or `AirPlay`.
- `play_fi_medium`: the raw PlayMedium value from the renderer.
- `airplay_session`: true while an AirPlay sender is connected, even when paused.
- `playfi_source`: the source the speaker reports in its Play-Fi broadcast, such as `airplay_media`.
- `spotify_entity`: the Spotify entity being mirrored during Spotify Connect playback.
- `group_leader`: the media player that leads the live group this speaker is
  in, on the leader and on every member, or `null` when it is not grouped or the
  leader is not set up in Home Assistant. `playfi_linked_to` keeps the raw
  Play-Fi id of the leader a member follows. See [Live groups](GROUPS.md#live-groups).
- `playfi_groups` and `spotify_groups`: the names of the saved speaker groups
  and Spotify groups the speaker holds. See [Groups](GROUPS.md).
  [`sensor.playfair_groups`](GROUPS.md#system-overview) shows every group of all
  speakers together.
- `power_sleep_mode`: the speaker's Power Sleep Timer (`true` or `false`), or
  `null` on a speaker without one. It was `null` on every model tested so far.
- `upnp_transport_state`, `cast_app_id` and `cast_connected`: these help with troubleshooting.

## Other entities

The integration also creates these entities:

- `sensor.loewe_klang_mr3_play_fi_session`: `available`, `paired` (holds a
  session), `linked` (member of a multiroom group) or `updating`.
- `binary_sensor.loewe_klang_mr3_chromecast_built_in_enabled`.
- `text.loewe_klang_mr3_speaker_name`: the name the speaker shows in AirPlay,
  Spotify Connect and UPnP. Changing it renames the speaker itself, as the
  Play-Fi app does; the Home Assistant device keeps its own name. Spotify
  Connect detection follows the new name.
- `number.loewe_klang_mr3_sync_delay`: extra audio delay in ms (0 to 1000), as
  the app's Sync Helper sets it. Use it when one speaker plays ahead of the
  others. Not verified on Loewe speakers yet.
- `number.loewe_klang_mr3_group_volume` and
  `number.loewe_klang_mr3_group_volume_share`: see
  [Group volume](GROUPS.md#group-volume).
- Disabled by default: headphone/line input, crossover, and auto power (the
  speaker's auto standby setting, from its broadcast).

Home theater mode is not shown: the only query that reports it (76) changes it
as well, so the integration never sends it.

And firmware diagnostic entities:

- `sensor.loewe_klang_mr3_play_fi_firmware`: the installed Play-Fi firmware revision.
- `sensor.loewe_klang_mr3_chromecast_firmware`: the Chromecast build (disabled by default).
- `binary_sensor.loewe_klang_mr3_firmware_update_available`: on when the Chromecast
  built-in reports a firmware update. The Chromecast part updates itself over the
  air; the **Play-Fi firmware is still updated through the Play-Fi app or a USB
  stick** — see [PROTOCOL.md](PROTOCOL.md) for why there is no in-app
  update button.

Example: play a file or stream.

```yaml
action: media_player.play_media
target:
  entity_id: media_player.loewe_klang_mr3
data:
  media_content_type: music
  media_content_id: https://example.com/stream.mp3
```

## Recovering a hung speaker

Now and then a speaker stays on Wi-Fi but stops answering, or gets stuck in a
Spotify Connect session, and only a power cycle brings it back. If it is on a
smart plug, pick that plug under **Configure** (Power switch). The speaker then
gets a **Power-cycle** button, and this automation recovers it on its own:

```yaml
triggers:
  - trigger: state
    entity_id: media_player.kitchen
    to: unavailable
    for: "00:10:00"
actions:
  - action: button.press
    target:
      entity_id: button.kitchen_power_cycle
```
