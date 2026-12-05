# Presets (favourites)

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

## Speakers saved with a preset

Playing a preset also links the speakers that were saved with it, like the
button does on the speaker. The play command itself starts the addressed
speaker only, so the integration links the others after the preset starts: it
waits for the speaker to hold a session, links each saved speaker that is set
up here, sets each to the leader's current volume, and restores the preset's
shuffle and repeat. Speakers that hold a session of their own (Spotify
Connect, AirPlay) or follow another leader are left alone, and a failed step
is only logged at debug level.

If the speaker hasn't started a few seconds after the play command, a play
command follows (the speaker acknowledges preset play even when it starts
nothing). The group is still restored afterwards: the restore waits for the
session that play command starts, and only gives up if none appears within
about 15 seconds. This follow-up is called off if you pause, stop, close the
zone, unjoin, play something else or pick another preset from Home Assistant
before it has finished. A preset played with its own button on the speaker needs
none of this: the speaker links the saved speakers itself.

## Saving a favourite from Home Assistant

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

## Changing and syncing presets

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

## When something starts on the speaker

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
