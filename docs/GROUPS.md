# Groups

## Live groups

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

`media_player.unjoin` takes any speaker out of the group, and the music goes on
for the others; see [Leaving a group](#leaving-a-group) for the leader.
`join` works on any speaker of the group: a member passes it on to its leader.
A speaker that joins plays as loud as the others (the median, times its own
[volume share](#group-volume)).

`group_members` lists the speakers that are heard, leader first, and
`group_leader` names the leader. Several groups can play at once, each with its
own leader and source.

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
- Play, pause, next, previous, shuffle and repeat on a member are sent to its
  leader, which controls the whole group. The member itself refuses play, next
  and previous, and accepts pause without acting on it, because the session
  belongs to the leader. Volume and mute stay local to the member.
- A member shows the leader's now-playing: state, source, title, artist, album
  and cover, when the leader is set up here. Its own announce carries the
  leader's id but no track data.

### Leaving a group

Play-Fi cannot hand a group over: the leader holds the music, and unlinking it
would end the music for everyone. So in a live group, **volume 0 means off**:

| | Member | Leader |
| --- | --- | --- |
| `unjoin` | Is unlinked; joining again takes 10 to 40 seconds | Goes silent at once, and is back at once |
| Volume 0, from Home Assistant or the buttons | Off, stays linked, is back at once | The same |

A speaker that is off shows as idle, without a track, and is not listed in
`group_members`. Its `group_standby` attribute is `true`, and `group_leader`
still names the leader. To switch it on again, turn it up, or `join` it from
any speaker of the group, which brings back its volume from before.

- When the music ends, every speaker that was off gets its old volume back.
- When nobody is heard any more, the music pauses. Turning a speaker that is
  still linked up again within 10 minutes starts it again.
- An announcement (`play_media` with `announce`) on a speaker that is off is
  skipped: on the leader it would end the music for everyone. New music on it
  is played, at its old volume, and replaces or ends the group's. To play a
  favourite for the group while its leader stays off, add
  `extra: {keep_standby: true}` to `play_media`.
- To move the music to another room, join the new room before the old one
  leaves. Once the last speaker has left, the music is paused on the speaker it
  was started on.
- To end the group for everyone, use [Close zone](#close-zone).

What stays visible: Spotify still names the speaker the music was started on,
and its volume slider may still move that speaker, which switches it on again.
The leader also has to stay powered.

A [shared line-in](#share-a-line-in) is different: `unjoin` on its source ends
the share, and volume 0 there is just a volume.

### Group volume

The leader's **Group volume** number sets the whole live group at once; it is
unavailable while the speaker leads no group. Each speaker plays at the group
volume times its own **Group volume share** (100 % unless you change it), so a
loud speaker can stay quieter than the rest. Speakers that are off in the group
stay off, except those the group volume itself took to 0. Changing a share moves
only that speaker. Volume buttons on a speaker, and its own volume slider, still change
that speaker alone.

## Share a line-in

`share_input` plays one speaker's line-in on others. Run it again to change the
speakers, or with the same ones to get them back in sync. `stop_sharing` ends
it. `join` and `unjoin` work too, but restart the share. Starting a share can
change the volume of the speakers that play along.

```yaml
action: playfair.share_input
target:
  entity_id: media_player.living_room   # the speaker with the cable
data:
  members:
    - media_player.kitchen
```

## Saved groups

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

`rename_group` gives a saved group another name. Every member of a Spotify
group should be set up in Home Assistant and online, because each one keeps the
name itself. Speakers do not always broadcast who the members are, so a missing
one may go unnoticed and keep the old name.

```yaml
action: playfair.rename_group
target:
  entity_id: media_player.living_room
data:
  name: Downstairs
  new_name: Ground floor
  spotify: true
```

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

## System overview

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
  - `standby`: those of them, or the leader, that are off in the group;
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

## Stereo pairs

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

Once the speakers report the pair, Home Assistant adds one **media player for
the pair**. It shows what the left speaker plays and sets volume and mute on
both. It goes away about half a minute after the pair is split. The two
speakers keep their own players; use those to join or group.

`rename_stereo_pair` (with a `name`), `swap_stereo_pair` and
`remove_stereo_pair` can target the pair or one of its speakers;
`remove_stereo_pair` then needs no other fields.

Both speakers are told about the pair. If the right speaker refuses, the left
one is taken out of the pair again and the action fails. The room name cannot
contain `$`.

Tested on two Loewe klang mr3: the pair made with `create_stereo_pair`
showed up in the Play-Fi app, and `remove_stereo_pair` was accepted by both
speakers. Other models are untested.

## Close zone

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
