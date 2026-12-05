# Playfair — local control of DTS Play-Fi speakers for Home Assistant

Playfair is a custom Home Assistant integration for **DTS Play-Fi** speakers,
starting with the **Loewe klang** series. It shows what is currently playing and
lets you control the speaker from Home Assistant, much like the Play-Fi app,
entirely on your local network.

> Formerly *Loewe klang (DTS Play-Fi)*, domain `loewe_klang`. See
> [Moving from loewe_klang](#moving-from-loewe_klang).

> This is an independent community project. It is not affiliated with,
> endorsed by or supported by Loewe, DTS, Xperi or Phorus. Product names are
> used only to describe which devices it works with.

This integration works with **any source** whereas the existing integrations (Cast, DLNA) only support their own protocol.

## Supported devices

Every DTS Play-Fi device speaks the same local protocol, so the integration is
being generalised from the Loewe klang to Play-Fi devices of other brands.

| Brand | Model | Status | Notes |
| --- | --- | --- | --- |
| Loewe | klang mr3 | ✅ Tested | Reference device; all features verified |
| Loewe | klang mr1 | ✅ Tested | |
| Loewe | klang mr5 | ✅ Tested | |
| Loewe | klang (other models) | 🟡 Expected | Same platform as the mr3; reports welcome |
| Philips | TAW6505 | 🟡 Expected | Same Play-Fi firmware as the klang; read queries verified, features not yet tested end to end. No preset buttons, so no presets |

Only devices on this list are discovered automatically. Any other Play-Fi
device can still be added by hand (**Add integration**, then enter its IP
address), and shows a Repairs notice that its support is experimental.

### Experimental: discover other Play-Fi devices

Turn on **Discover other Play-Fi devices (experimental)** in the options of
any configured speaker, and Home Assistant also offers Play-Fi devices that are
not on the list. The option takes effect the next time such a device announces itself,
at the latest after a restart. If you try one, please open an issue with its
diagnostics download so it can be added. How a device gets onto the list is
described in [docs/ADDING_A_DEVICE.md](docs/ADDING_A_DEVICE.md).

## Features

### Now playing and control

The speaker can be fed by several sources. The integration follows whichever
one is active and shows it on a single media player:

| | Google Cast | UPnP / DLNA | AirPlay | Spotify Connect | Other Play-Fi services⁴ |
| --- | :---: | :---: | :---: | :---: | :---: |
| Title and artist | ✓ | ✓ | ✓ | ✓ | ✓ |
| Album | ✓ | ✓ | ✓¹ | ✓ | ✓ |
| Cover art | ✓ | ✓ | ✓ | ✓ | ✓ |
| Progress and duration | ✓ | ✓ | – | ✓³ | – |
| Volume and mute | ✓ | ✓ | ✓ | ✓ | ✓ |
| Play and pause | ✓ | ✓ | ✓ | ✓ | ✓⁵ |
| Next and previous | ✓² | ✓ | ✓ | ✓ | ✓⁵ |
| Seek | ✓² | ✓ | – | ✓³ | – |
| Stop | ✓ | ✓ | – | pauses | – |
| Shuffle and repeat | – | ✓ | – | ✓⁵ | ✓⁵ |
| Source shown as | `Chromecast: <app>` | `DLNA`, … | `AirPlay` | `Spotify Connect` | Service name, e.g. `Tidal` |
| Data comes from | Cast media status | UPnP renderer | The speaker's Play-Fi broadcast | Home Assistant's Spotify integration, or the speaker's Play-Fi broadcast | The speaker's Play-Fi broadcast |

¹ Shown when the AirPlay sender provides it.

² When the Cast app allows it.

³ Only with Home Assistant's Spotify integration set up. The Play-Fi broadcast
has no position.

⁴ Services started from the Play-Fi app, such as Tidal, Qobuz, Deezer or
internet radio. They are handled generically from the same broadcast and have
not been tested, because they need subscriptions. Radio streams that report
only a station show the station as the title.

⁵ Only the controls the speaker marks as available for that service.

A speaker whose line-in (AUX) input is shared from the Play-Fi app shows as
playing, with source and title `Line in`. The speaker announces no track
data or transport controls for it, so there is nothing else to show or
control; volume still works.

Volume and mute work the same for every source: they use the Cast receiver's
master volume, with UPnP as fallback. See [AirPlay](#airplay) and
[Spotify Connect](#spotify-connect) for how those two work and what they need.

### Other features

| Feature | How it works |
| --- | --- |
| Play media, TTS and the media browser | Cast default media receiver, with DLNA push as fallback |
| Auto discovery | SSDP. The speaker announces itself as a Phorus MediaRenderer |
| Presets (favourites) | The presets stored on the speaker's buttons, as sources, in the media browser, as a sensor and in a dashboard card. Read and played over Play-Fi |
| Multiroom groups | Join and unjoin speakers live with `media_player.join` and `unjoin`, save Play-Fi speaker groups and Spotify groups, create stereo pairs and close a zone. See [Groups](#groups) |
| Play-Fi settings | Session state (available, paired, linked, updating), Chromecast built-in enabled, and (disabled by default) headphone/line input and crossover |
| Firmware version sensors | Play-Fi firmware and (optional) Chromecast firmware, read from the speaker |
| Firmware update available | Chromecast built-in update flag from the device's setup info |
| Firmware behind | A Repairs notice for a speaker on older Play-Fi firmware than another of your speakers of the same model |
| Speaker health | A Repairs notice when a speaker hasn't answered for 5 minutes, telling a hung speaker (still broadcasting) from one that is off. With a smart plug set in the options, a **Power-cycle** button switches it off for 10 seconds and on again |
| Diagnostics download | Raw UPnP, Cast and Play-Fi state, for troubleshooting |

Tested on a Loewe klang mr3 with Home Assistant 2026.2.3 and 2026.10.4.

## Installation

### HACS

1. In HACS, open **Custom repositories**.
2. Add this repository's URL with the category **Integration**.
3. Install **Playfair (DTS Play-Fi)** and restart Home Assistant.

### Manual

Copy `custom_components/playfair` into your Home Assistant
`config/custom_components/` folder and restart Home Assistant.

## Setup

The speaker is normally discovered automatically. Confirm it under
**Settings → Devices & services**. You can also add it manually by choosing
**Add integration → Playfair** and entering the speaker's IP address.

Give the speaker a fixed IP address in your router if you can. If its address
changes, SSDP rediscovery offers to move the entry once the old address stops
answering as this speaker. If the speaker serves UPnP on another port (it
usually uses 49152, but has been seen moving after a restart), the
integration finds it on its own.

While the UPnP renderer is down but the speaker still sends its Play-Fi
broadcast, the media player stays available with what the broadcast reports
(AirPlay, Spotify Connect, Play-Fi services) and shows `upnp_reachable: false`.

The speaker also shows up in Home Assistant's built-in **Google Cast** and
**DLNA Digital Media Renderer** integrations. You can ignore those discoveries,
or keep the Cast entity alongside this one.

## Entity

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
  Play-Fi id of the leader a member follows. See [Live groups](#live-groups).
- `playfi_groups` and `spotify_groups`: the names of the saved speaker groups
  and Spotify groups the speaker holds. See [Groups](#groups).
  [`sensor.playfair_groups`](#system-overview) shows every group of all
  speakers together.
- `power_sleep_mode`: the speaker's Power Sleep Timer (`true` or `false`), or
  `null` on a speaker without one. It was `null` on every model tested so far.
- `upnp_transport_state`, `cast_app_id` and `cast_connected`: these help with troubleshooting.

### Presets

The presets stored on the speaker (the favourite buttons on top) are read from
the speaker every 5 minutes, and fresh before every play. Only the five button
slots (1 to 5) are shown: the MR3 also stores a record with id 0 that no button
plays, and it is left out.

Speakers without preset buttons, such as the Philips TAW6505, cannot hold
presets at all: Play-Fi only keeps favourites on speakers that have buttons,
and the first one always has to be saved with a button. On such a speaker the
media player's `preset_buttons` attribute is `false`, `save_preset` and
`set_preset` say so, `sync_presets`, **Copy to all speakers** and
**Share favourites** leave it out, and the presets card shows a note instead
of the save panel. Its Presets sensor stays at 0.


- They are the media player's **sources**: picking `Preset 2: …` plays slot 2.
- They appear under **Presets** in the media browser.
- `sensor.loewe_klang_mr3_presets` holds the number of presets, with each
  preset's slot, name (the playlist, album or show it plays), track, artist,
  album, service, volume, shuffle and repeat in its `presets` attribute.
- `play_media` plays a slot directly:

```yaml
action: media_player.play_media
target:
  entity_id: media_player.loewe_klang_mr3
data:
  media_content_type: preset
  media_content_id: "2"   # the slot (button) number
```

Playing a preset also links the speakers that were saved with it, like the
button does on the speaker: see
[When something starts on the speaker](#when-something-starts-on-the-speaker).

#### When something starts on the speaker

`event.<speaker>_session_started` fires within a few seconds of the speaker
starting to play on its own, read from its own broadcast:

| Event type | When | Extra attributes |
| --- | --- | --- |
| `preset` | A stored preset started: a favourite button pressed, or a preset played from Home Assistant | `slot`, `preset` (its name), `media_content_id` (what it plays, e.g. `spotify:album:…`), `started_by` (`speaker` or `home_assistant`) |
| `spotify_connect` | Spotify Connect started on the speaker (not from a preset) | |
| `airplay` | An AirPlay sender started playing | |
| `other` | Another Play-Fi service started | |
| `resumed` | The same track plays again after a pause, e.g. play pressed in the Spotify app | |

Every event also has `source`, `title` and `artist`. `media_content_id` can be
played on another player directly, for example a Music Assistant group with
`music_assistant.play_media`, instead of handing the speaker's session over. A preset is recognised by
the track it was saved on, so a preset whose playlist starts somewhere else
shows up as `spotify_connect`. Hand a pressed favourite to a group, for
example:

```yaml
triggers:
  - trigger: state
    entity_id: event.kitchen_session_started
    attribute: event_type
    to: preset
actions:
  - action: media_player.join
    target:
      entity_id: media_player.my_group
    data:
      group_members: [media_player.kitchen]
```

A preset plays on the addressed speaker only; speakers saved with it are not
joined by the play command. The integration links them itself after the
preset starts: it waits for the speaker to hold a session, links each saved
speaker that is set up here, sets each to the leader's current volume, and
restores the preset's shuffle and repeat. Speakers that hold a session of
their own (Spotify Connect, AirPlay) or follow another leader are left alone,
and a failed step is only logged at debug level. If the speaker hasn't started
a few seconds after the play command, a play command follows (the speaker
acknowledges preset play even when it starts nothing), and the group is not
restored. A preset played with its own button on the speaker needs none of
this: the speaker links the saved speakers itself.

#### Saving a favourite from Home Assistant

A speaker saves a favourite from its button only while it is the Spotify
Connect target itself. In a Music Assistant group it plays the group's stream,
so holding a button there saves nothing, and the speaker reports no button
hold to Home Assistant. `save_preset` writes one instead, also while grouped:

```yaml
# What Spotify plays now (on any device, including the group's Spotify Connect
# device): the playlist or album it plays from, or the track if there is none.
action: playfair.save_preset
target:
  entity_id: media_player.loewe_klang_mr3
data:
  slot: 3

# A link from Spotify's Share menu, or a spotify: URI, with the name to show.
action: playfair.save_preset
target:
  entity_id: media_player.loewe_klang_mr3
data:
  slot: 4
  media: https://open.spotify.com/playlist/37i9dQZF1DX4WYpdgoIcn6
  name: Chill Hits
```

What is playing comes from Home Assistant's Spotify integration (the
`spotify_entity` option, or any Spotify account). The button keeps its volume,
shuffle and repeat, and linked speakers are cleared. The speaker must already
hold one favourite saved from its button, and a new slot lights its button
only after it is pressed there once. With **Share favourites** on, the saved
favourite is copied to the other sharing speakers like any other change. The
presets card does the same from its bookmark button.

#### Changing and syncing presets

Two actions write to the speaker's preset store. Both only work for Spotify
presets, and only on a speaker that already has one preset saved from its
button (speakers without buttons are skipped by `sync_presets`):

```yaml
# Unlink the speakers that were grouped when the preset was saved, and set
# shuffle. linked_speakers: [] unlinks; a list of speakers replaces the links.
action: playfair.set_preset
target:
  entity_id: media_player.loewe_klang_mr3
data:
  slot: 2
  linked_speakers: []
  shuffle: true

# Copy this speaker's presets to other speakers, slot for slot, unlinked.
action: playfair.sync_presets
target:
  entity_id: media_player.loewe_klang_mr3
data:
  targets:
    - media_player.kitchen
    - media_player.bathroom
```

To keep all speakers in sync automatically, turn on **Share favourites** in
the options of each speaker that should take part. A favourite saved or changed
on any of them (with its button, in the Play-Fi app or by `set_preset`) is then
copied to all the others within a few minutes. Start everyone from the same set
once with `sync_presets` or the presets card's **Copy to all speakers** button
(it asks for a second tap, since it overwrites their slots). Nothing is copied
when Home Assistant starts or after a speaker was unreachable (a restart can
bring back old presets), only changes seen afterwards. The first favourite on a
speaker with none is not shared either; a speaker that was
offline when something changed is caught up by the next sync.

A slot that is new on a speaker plays, but its button only lights after you
press it there once. The speaker can restore earlier presets after a reboot
or a cloud sync, so check the Presets sensor after one. Pressing a preset button pulls Spotify onto the speaker, and the
media player's `source` switches to `Spotify Connect` within a few seconds
from the speaker's own broadcast, with no need to poll Spotify. That makes a
direct trigger for "a favourite button was pressed":

```yaml
triggers:
  - trigger: state
    entity_id: media_player.loewe_klang_mr3
    attribute: source
    to: Spotify Connect
```

### Other entities

The integration also creates these entities:

- `sensor.loewe_klang_mr3_play_fi_session`: `available`, `paired` (holds a
  session), `linked` (member of a multiroom group) or `updating`.
- `binary_sensor.loewe_klang_mr3_chromecast_built_in_enabled`.
- `text.loewe_klang_mr3_speaker_name`: the name the speaker shows in AirPlay,
  Spotify Connect and UPnP. Changing it renames the speaker itself, as the
  Play-Fi app does; the Home Assistant device keeps its own name. Spotify
  Connect detection follows the new name.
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
  stick** — see [docs/PROTOCOL.md](docs/PROTOCOL.md) for why there is no in-app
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

### Recovering a hung speaker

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

## Dashboard cards

The integration includes four cards. They load automatically, with no resource
to add, and appear in the card picker.

| Card | Shows |
| --- | --- |
| `custom:playfair-player-card` | Cover art, transport controls, progress and volume |
| `custom:playfair-mini-card` | Compact now playing with play/pause, next and volume |
| `custom:playfair-status-card` | Source, Cast and AirPlay connections, Play-Fi session, presets and firmware |
| `custom:playfair-presets-card` | The presets stored on the speaker; tap one to play it |

```yaml
type: custom:playfair-player-card
entity: media_player.loewe_klang_mr3
```

All four accept an optional `name`. The presets card accepts
`show_details: false` to show only the preset names, and `show_sync: false`
to hide its **Copy to all speakers** button, and `show_save: false` to hide
its **Save to a button** panel (what Spotify plays now, or a pasted Spotify
link, saved to button 1 to 5). The player and mini cards accept
`show_volume: false`, and the player card accepts `show_progress: false`.
Controls only appear when the current source supports them.

## Blueprints

### Volume buttons join and leave a Music Assistant group

[![Import blueprint](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fgbmd%2Fplayfair%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fplayfair%2Fvolume_buttons_join_music_assistant_group.yaml)

Walk up to a speaker and press **volume up**: while a Music Assistant group is
playing, an idle speaker joins it. Turn a speaker in the group **all the way
down** and it leaves; its volume goes back to the group's, so the next join is
audible. Only presses on the speaker itself count; changes made by Home
Assistant, scripts or Music Assistant are ignored.

Create one automation per speaker: pick the speaker's Playfair media player,
the same speaker's Music Assistant player and the group. For a stereo pair, add
the other half as a partner in both automations.

Why volume: a short press on an idle speaker sends nothing to Home Assistant
(no broadcast, UPnP or Cast change), while every volume step is broadcast
within about a second. Needs 0.9.17 or later.

File: [`blueprints/automation/playfair/volume_buttons_join_music_assistant_group.yaml`](blueprints/automation/playfair/volume_buttons_join_music_assistant_group.yaml)

### Volume buttons join and leave a live Play-Fi group

[![Import blueprint](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fgbmd%2Fplayfair%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fplayfair%2Fvolume_buttons_join_playfi_group.yaml)

The same gestures without Music Assistant, on a [live group](#live-groups):
while a speaker leads a playing group (Spotify Connect, a favourite, or a
Play-Fi app service such as TuneIn), press **volume up** on an idle speaker
and it is linked to that leader with `media_player.join`, at the group's
volume. Turn a member **all the way down** and `media_player.unjoin` takes it
out; its volume goes back to the leader's. The leader itself never leaves
this way, because unjoining the leader unlinks every member.

Create one automation per speaker and pick its Playfair media player. For a
stereo pair, add the other half as a partner in both automations. **Groups to
join** limits it to groups that hold one of the chosen speakers; left empty,
the speaker joins the biggest playing group whose music members can follow
(not Chromecast or AirPlay). Volume 0 is ignored for the first 10 seconds
after the leader starts playing, because a speaker near 0 can briefly report
0 while a stream starts.

File: [`blueprints/automation/playfair/volume_buttons_join_playfi_group.yaml`](blueprints/automation/playfair/volume_buttons_join_playfi_group.yaml)

## AirPlay

When you AirPlay to the speaker from an iPhone or Mac, neither UPnP nor Cast
sees the session. The speaker does, though: it relays the sender's track
metadata and accepts transport commands over the local Play-Fi protocol, the
same way the Play-Fi app shows and controls AirPlay from another device.

The integration listens to the speaker's Play-Fi status broadcast and shows the
title, artist, album and play/pause state with source `AirPlay`. Play, pause,
next and previous are sent back to the speaker, which forwards them to the
AirPlay sender. Volume uses the Cast master volume as usual. Reading the broadcast is
passive, so it never interrupts what is playing.

State changes appear within a couple of seconds, at the speaker's broadcast
rate. The album appears when the sender provides it, and cover art comes from
the speaker, which keeps the current track's picture. There is no progress bar
or seeking for AirPlay, because the speaker does not report the position.

Network requirements:

- Home Assistant must receive **UDP broadcasts on port 10102** from the
  speaker. This works out of the box on Home Assistant OS and in containers
  with host networking. In a bridged Docker or VM network the broadcast does
  not arrive.
- Home Assistant must reach the speaker on **TCP port 10113** for control.

If the broadcast is unavailable, an AirPlay session still shows as state `on`
with source `AirPlay` and volume control only. The protocol details are in
[docs/PLAYFI_CONTROL.md](docs/PLAYFI_CONTROL.md).

## Spotify Connect

When you play from the Spotify app with the speaker as the target, the speaker
streams from Spotify by itself, so neither UPnP nor Cast sees the session. The
integration gets it from one of two places.

**Without any setup**, it reads the speaker's Play-Fi broadcast, the same one
used for [AirPlay](#airplay). That gives the track, artist, album, cover art
and play/pause state with source `Spotify Connect`. Play, pause, next and
previous are sent to the speaker. Updates arrive within a couple of seconds.
The broadcast carries no playback position, so there is no progress bar or
seeking. The same network requirements as AirPlay apply.

**With Home Assistant's built-in Spotify integration** set up, that takes
priority and adds progress, duration and seeking. Commands then go through
Spotify. Any Spotify account in Home Assistant that is playing on this speaker
is picked up automatically. To limit it to one account, open **Settings →
Devices & services → Playfair → Configure** and pick that account's Spotify
entity. Updates arrive at the Spotify integration's polling rate, so a track
change can take up to about 30 seconds to show.

Cast and UPnP sessions on the speaker take priority over both.

## Groups

### Live groups

Any speaker that is playing can lead a group. Join others to it with Home
Assistant's standard action, and they play the same stream in sync, Loewe and
Philips mixed:

```yaml
action: media_player.join
target:
  entity_id: media_player.living_room   # the leader, already playing
data:
  group_members:
    - media_player.kitchen
    - media_player.hallway
```

`media_player.unjoin` on a member takes it out of the group; on the leader it
unlinks every member. `group_members` lists the group, leader first, on the
leader and on every member, and `group_leader` names the leader. Several
groups can play at once, each with its own leader and source.

The group is read from the speakers' broadcasts. A speaker that has sent
nothing for 30 seconds, for example because it was switched off, drops out of
its group. If the leader is not set up in Home Assistant, `group_members` is
empty on its members, so that no member is shown as the leader.

What the leader plays decides whether members can follow:

| Leader plays | Members play along |
| --- | --- |
| Spotify Connect | Yes |
| A favourite (preset button, or `play_media` with a preset) | Yes |
| A service started in the Play-Fi app (tested with TuneIn) | Yes |
| Line in (shared by the Play-Fi app) | Yes |
| Chromecast: `play_media` URLs, TTS, Music Assistant | No |
| AirPlay | No |

With Chromecast or AirPlay the speaker would accept the link, but the members
never start, so `media_player.join` refuses such a leader with an error. Use
Music Assistant's own groups for those.

- The leader has to be playing. A speaker with nothing playing refuses the
  join.
- A member takes 10 to 40 seconds to start playing.
- Pausing the leader keeps the group. Switching the leader to another source
  (for example from Spotify to AirPlay or Chromecast), or ending its session,
  ends the group.
- A Play-Fi app service such as TuneIn runs from the phone with the Play-Fi
  app, so Home Assistant cannot start one by itself; only join speakers to it.
  The same goes for sharing a speaker's line-in (AUX) input: start it in the
  Play-Fi app, then join speakers to that one.
- A speaker that is a member cannot lead; join to its leader instead.

### Saved groups

The integration also saves the same groups the Play-Fi app does. There are two
kinds, and only one of them plays together:

- A **speaker group** is a saved selection for the Play-Fi app. Saving one
  links nothing, and the members do not follow what the leader plays.
- A **Spotify group** shows up in the Spotify app as one speaker. Cast to it
  from Spotify and it plays on every member.

Target the speaker that should lead the group and list the others:

```yaml
action: playfair.create_group
target:
  entity_id: media_player.living_room
data:
  name: Downstairs
  members:
    - media_player.kitchen
    - media_player.hallway
  spotify: true   # false (the default) saves a speaker group
```

```yaml
action: playfair.delete_group
target:
  entity_id: media_player.living_room
data:
  name: Downstairs
  spotify: true
```

`delete_group` removes the group from every speaker that still holds it, also
the copies the Play-Fi app leaves on members. Each speaker's `playfi_groups`
and `spotify_groups` attributes show which groups it holds.

To change who is in a Spotify group, run `create_group` again with the new
list; speakers left out are removed from it. Then cast to the group again
**from the Spotify app**. Spotify keeps the old line-up until you do, and
starting the group from Home Assistant (`select_source` on the Spotify media
player) did not bring in new members in testing.

Tested on Loewe klang mr1, mr3 and mr5 and a Philips TAW6505, mixed in one
group. Things to know:

- A speaker that has just been added may only join after a re-cast from the
  Spotify app. The Philips needed this the first time.
- On one mr3, a Spotify group it led stayed silent while Home Assistant showed
  it playing. If a group stays silent, make another speaker the leader.
- Music Assistant can take the speakers over while you try groups out (for
  example a Music Assistant sync group, or automations that start music). Stop
  it and pause those automations while testing.

### System overview

Each speaker only shows its own side of a group. `sensor.playfair_groups`
shows the whole Play-Fi system in one place: its state is the number of live
groups, and its attributes list every group, however many play at once (say
one speaker leading a Spotify group and another leading TuneIn from the
Play-Fi app, each with its own members).

- `live_groups`: one entry per live group, with
  - `leader`: the leader's media player, or `null` if that speaker is not set
    up in Home Assistant (then only `leader_playfi_id` is known);
  - `leader_playfi_id`: the leader's Play-Fi id;
  - `members`: the members' media players, without the leader;
  - `source`: what the leader plays, such as `Spotify Connect` or `TuneIn`;
  - `playing`: whether the leader is playing;
  - `followable`: `false` while the leader plays Chromecast or AirPlay, which
    the members cannot follow (see [Live groups](#live-groups)).

  `source`, `playing` and `followable` are `null` while the leader is not set
  up here or offline.
- `ungrouped`: speakers that are on and in no live group.
- `saved_speaker_groups` and `spotify_groups`: the saved groups, each listed
  once with its `name`, `leader` (and `leader_playfi_id`) and `members`. For a
  speaker group the members are the speakers that hold a copy; a Spotify
  group lists its members itself, and `member_playfi_ids` also has those that
  are not set up here. Unlike `live_groups`, these member lists include the
  leader.
- `offline`: speakers that have not broadcast for 30 seconds. What they
  last reported is left out of everything above.

The sensor belongs to the integration rather than to one speaker: it sits on a
**Playfair** service device, stays while any speaker is loaded, and keeps its
entity ID when speakers are reloaded or removed.

Tested with seven speakers (Loewe klang and a Philips TAW6505),
including a live Spotify group of a Loewe leader with a Loewe and a Philips
member.

A Markdown card that lists every group:

```yaml
type: markdown
title: Play-Fi groups
content: >-
  {% set s = 'sensor.playfair_groups' %}
  {% for g in state_attr(s, 'live_groups') or [] %}
  **{{ state_attr(g.leader, 'friendly_name') if g.leader else g.leader_playfi_id }}**
  ({{ g.source or 'unknown' }}{{ ', paused' if g.playing == false }}{{
  ', members cannot follow' if g.followable == false }}):
  {{ g.members | map('state_attr', 'friendly_name') | join(', ') }}

  {% else %}
  No live groups.

  {% endfor %}
  {% set alone = state_attr(s, 'ungrouped') or [] %}
  {% if alone %}On their own: {{ alone | map('state_attr', 'friendly_name') | join(', ') }}
  {% endif %}

  Saved: {{ (state_attr(s, 'saved_speaker_groups') or []) | map(attribute='name') | join(', ') or 'none' }}
  · Spotify: {{ (state_attr(s, 'spotify_groups') or []) | map(attribute='name') | join(', ') or 'none' }}
```

An automation that tells you when a speaker joins a group whose leader plays
something the members cannot follow:

```yaml
triggers:
  - trigger: state
    entity_id: sensor.playfair_groups
    attribute: live_groups
conditions:
  - condition: template
    value_template: >-
      {{ trigger.to_state.attributes.live_groups
         | selectattr('followable', 'false') | list | count > 0 }}
actions:
  - action: persistent_notification.create
    data:
      title: Play-Fi group stays silent
      message: >-
        {% for g in trigger.to_state.attributes.live_groups
           | selectattr('followable', 'false') %}
        {{ g.leader or g.leader_playfi_id }} plays {{ g.source }}, which
        {{ g.members | join(', ') }} cannot follow.
        {% endfor %}
```

### Stereo pairs

Two speakers can be paired into one stereo pair, as in the Play-Fi app. Target
the speaker that should play the **left** channel, and name the right one and
the room:

```yaml
action: playfair.create_stereo_pair
target:
  entity_id: media_player.living_room_left   # plays the left channel
data:
  right: media_player.living_room_right
  name: Living room
```

Removing the pair takes the same target and fields:

```yaml
action: playfair.remove_stereo_pair
target:
  entity_id: media_player.living_room_left
data:
  right: media_player.living_room_right
  name: Living room
```

Both speakers are told about the pair. If the right speaker refuses, the left
one is taken out of the pair again and the action fails. The room name cannot
contain `$`.

Tested on two Loewe klang mr3: the pair made with `create_stereo_pair`
showed up in the Play-Fi app, and `remove_stereo_pair` was accepted by both
speakers. Other models are untested.

### Close zone

`playfair.close_zone` does what **Close zone** does in the Play-Fi app: the
speaker stops playing and ends its session, its live group is dissolved, and
the speakers go idle. It can target several speakers at once. The command is
the one the app sends for Close zone (captured from the app); the action was
tested on Loewe klang mr3, so far only on idle speakers.

```yaml
action: playfair.close_zone
target:
  entity_id: media_player.living_room
```

## Limitations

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
  the leader is set up here. Its volume and mute stay its own.
- **Zones**, **input switching** and **EQ** have no usable local API, so they
  are not supported.
- **Shuffle and repeat** for Spotify Connect and other Play-Fi services only
  appear when the speaker advertises those controls for the session.
- **UPnP volume** on this firmware is a per-session DLNA value that the speaker
  may ignore. Volume and mute therefore go through Cast whenever it is
  connected.

## Security

Run this integration on a trusted network. It is limited by the protocols the
speaker offers:

- **No authentication on local protocols.** UPnP, Play-Fi control (TCP/10113)
  and Play-Fi broadcasts (UDP/10102) don't authenticate anyone. Anyone on the
  LAN can control the speaker and forge the state it reports, including what
  Home Assistant shows as playing.
- **Unverified Cast TLS.** pychromecast doesn't verify the Cast TLS certificate
  and has no option to do so, so someone able to intercept LAN traffic could
  impersonate the Cast receiver.

## Moving from loewe_klang

Playfair is the same integration under a new domain (`playfair` instead of
`loewe_klang`), so that it can cover Play-Fi devices beyond Loewe. Home
Assistant cannot move a speaker from one domain to another, so switching is a
one-time manual step:

1. Note your options (Spotify entity, power switch, Share favourites).
2. Remove the speaker under **Settings → Devices & services → Loewe klang**.
3. Remove the old integration in HACS (or delete
   `custom_components/loewe_klang`), install Playfair and restart.
4. Add the speaker again (it is discovered) and set the options again.

Entity IDs follow the speaker's name, so `media_player.loewe_klang_mr3` and the
other entities keep their IDs. What changes:

| Before | After |
| --- | --- |
| `loewe_klang.save_preset`, `set_preset`, `sync_presets`, `playfi_debug` | `playfair.save_preset`, … |
| `custom:loewe-klang-player-card` (and `mini`, `status`, `presets`) | `custom:playfair-player-card`, … |
| `loewe_klang://preset/2` media IDs | `playfair://preset/2` |
| Blueprint in `blueprints/automation/loewe_klang/` | `blueprints/automation/playfair/`; import it again |

## Development

```bash
uv venv -p 3.13 .venv
VIRTUAL_ENV=.venv uv pip install -r requirements_test.txt
.venv/bin/ruff check custom_components tests
.venv/bin/python -m pytest
```

CI runs hassfest, the HACS validation and these tests on every push and pull
request.

The tests use responses recorded from a real klang mr3, stored under
`tests/fixtures`, and Play-Fi frames captured off the wire (`tests/test_playfi.py`).
See [docs/PROTOCOL.md](docs/PROTOCOL.md) for the speaker's network interfaces,
[docs/PLAYFI_CONTROL.md](docs/PLAYFI_CONTROL.md) for the Play-Fi protocol and
[docs/PLAYFI_QUERIES.md](docs/PLAYFI_QUERIES.md) for the control queries.

## Contributors

- [lassi](https://github.com/lassihi)
- [gbmd](https://github.com/gbmd)
