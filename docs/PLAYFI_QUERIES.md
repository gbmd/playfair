# Play-Fi control queries

Reference for the `<query>` IDs the speaker's control port (TCP 10113) accepts.
Framing and cipher are in [PLAYFI_CONTROL.md](PLAYFI_CONTROL.md); this file
describes what each ID does and what it returns.

The integration uses 23 (rename), 31 (transport, including shuffle and repeat), 17 and 56
(volume), 36 (sync delay), 11 and 21 (rename groups), 13, 14, 15 and 40 (stereo pairs), 3, 34
and 39 (line-in sharing), 60, 61 and 66 (read, write and play presets), 8 and 12 (save and
delete speaker groups), 18 and 19 (save and remove Spotify groups), 32 and 33
(live multiroom link and unlink) and the
reads 1, 37, 71 and 80. Everything else is documented for completeness. The integration
refuses to build any other query (`playfi.SAFE_QUERIES`). The one exception is
the `playfi_debug` action, which sends a hand-written status, volume, group or
link query (1, 8, 9, 10, 17, 32 or 33), or a playback handover (50), and can
change stored groups.

## Request and reply shape

A request is an `<api>` document with the query ID and the command's own
children:

```xml
<api><query>31</query><transport>6</transport></api>
```

A reply is an `<api>` document whose element is named after the command:

```xml
<api><transport>granted</transport></api>
```

The result value is `granted`, `denied`, or one of the `denied-*` reasons
(`denied-full`, `denied-cleanup`, `denied-pairing-not-allowed`,
`denied-windows-nopremium`, `denied-windows-deviceupdating`).

`granted` means the speaker accepted the document. It does **not** mean the
command had an effect: several handlers reply `granted` without validating
their arguments, and some commands are accepted and silently dropped.

## Risk levels

| Mark | Meaning |
| --- | --- |
| **Read** | Returns data and does not change state. Safe to poll. |
| **Ack** | Replies `granted` or `denied` to a bare query. Effect unknown. |
| **Write** | Changes speaker state. |
| **Disruptive** | Can reboot, sleep or disconnect the speaker. |

Treat every **Ack** row as a possible write.

## Queries used by the integration

| ID | Reply element | Risk | Notes |
| --- | --- | --- | --- |
| 1 | `status` | Read | Session state. See [Session plumbing](#session-plumbing). |
| 8 | `group_add_device` | Write | Save a speaker group. See [Grouping and multichannel](#grouping-and-multichannel). |
| 12 | `group_delete` | Write | Delete a saved speaker group. See [Grouping and multichannel](#grouping-and-multichannel). |
| 18 | `service_group_add` | Write | Save a Spotify group. |
| 19 | `service_group_remove` | Write | Remove a Spotify group. |
| 11 | `group_rename` | Write | Rename a saved speaker group. See [Renaming groups](#renaming-groups). |
| 21 | `service_group_rename` | Write | Rename a Spotify group. See [Renaming groups](#renaming-groups). |
| 17 | `remote_volume` | Write | The volume of the speaker it is sent to, 0 to 100: `<remotevolume><volume>N</volume><volumeinternal>N</volumeinternal></remotevolume>`. Used when Cast does not take the volume, before UPnP. Reported by [ha-playfi](https://github.com/ak111pro/ha-playfi) and verified on a Loewe mr3. |
| 36 | `dspdelay` | Write | Extra audio delay in ms, the app's Sync Helper (0 to 1000): `<dspdelay><delayms>N</delayms></dspdelay>`. The broadcast reports it as `<additionaldspdelay>`. Reported by [ha-playfi](https://github.com/ak111pro/ha-playfi) and verified on a Loewe mr3. |
| 32 | `remotelink` | Write | Link a member to the playing leader. See [Live multiroom link](#live-multiroom-link). |
| 33 | `remoteunlink` | Write | Unlink a member from its leader. |
| 23 | `change_name` | Write | Rename the speaker. See [Identity and network](#identity-and-network). |
| 31 | `transport` | Write | Transport control. `<transport>` takes `0` shuffle-on, `1` shuffle-off, `2` repeat-on, `3` repeat-off, `4` previous, `5` next, `6` play, `7` pause. The toggles (0 to 3) are `denied` on a speaker with no session (query 1 `available`). Two commands sent back to back lose the second: send them about 0.5 s apart (verified on an MR3). |
| 37 | `headfi` | Read | Headphone/line input. See [Audio settings](#audio-settings). |
| 56 | `remote_volumes_request` | Write | Remote volume. `<remotevolumes>` carries `<deviceids>`, `<volumes>` and `<internalvolumes>`, each a colon-separated list. A volume of `255` mutes. The integration sends it to a live-group member itself (the member's host and id) when a preset group is restored and when the member's volume is changed from Home Assistant; master volume otherwise goes through Cast or UPnP. |
| 60 | `presetmanagement` | Read | Preset store. See [Presets](#presets). |
| 61 | `presetmanagement` | Write | Save, update or delete a preset. See [Presets](#presets). |
| 66 | `presetindexplay` | Write | Play a preset. See [Presets](#presets). |
| 71 | `get_crossover` | Read | Crossover. See [Audio settings](#audio-settings). |
| 80 | `cast` | Read | Cast state and version. See [Cast, firmware and cloud services](#cast-firmware-and-cloud-services). |

## Presets

| ID | Reply element | Risk | Notes |
| --- | --- | --- | --- |
| 60 | `presetmanagement` | **Read** | Returns the stored presets. Each preset arrives in its own `<presetmanagement>` element with `index`, `count` and a `<preset-NNN>` child holding `id`, `playlisttoken`, `artist`, `album`, `trackname`, `service`, `linkeddeviceids`, `devicevolumes`, `primaryvolume`, `shufflemode` and `repeatmode`. The `id` is the preset's slot, not its position: a store can return ids 1, 2 and 5 at indexes 0 to 2. The request's `<index>`/`<count>` are ignored; the whole store is always returned. A speaker with no presets answers `resultcode` 1 and `denied`. Titles are escaped more than once in places (`&amp;apos;`, up to three levels seen); the integration unescapes until the text stops changing. |
| 61 | `presetmanagement` | **Write** | Saves, updates or deletes a preset. The record goes flat inside `<presetmanagement>`: `<api><query>61</query><presetmanagement><id>3</id><playlisttoken>…</playlisttoken>…</presetmanagement></api>`. Writing back the exact record query 60 returned, with only the changed fields replaced, is accepted (verified). The document carries the full preset record (`id`, `playlisttoken`, `artist`, `album`, `trackname`, `imageurl`, `service`, `stationid`, `serviceicon`, `extra`, `contenttype`, `trackindex`, `trackoffset`, `shufflemode`, `repeatmode`, `username`, `clmode`, `sqt`, `primaryvolume`, `linkeddeviceids`, `devicevolumes`). A document with only `<id>` deletes that slot. The integration never sends this form: it has no delete action. Persisted fields are `primaryvolume`, `shufflemode`, `repeatmode`, `clmode`, `sqt` and, on create, the metadata fields; `trackoffset`, `contenttype`, `extra` and `username` are not persisted. The `playlisttoken` is not validated at save time. Only `service` `spotify_media` is accepted; other sources are rejected. The first preset on a unit has to be created from the physical preset button, after which 61 can create and update slots. A unit without preset buttons (Philips TAW6505) answers 60 with `denied` and refuses 61 the same way, so it never holds presets. A slot created over the network does not light its physical button until that slot is activated once from the button. Delete is a runtime change and can be undone by a reboot or a cloud sync. |
| 66 | `presetindexplay` | Write | Plays a preset: `<api><query>66</query><presetindexplay><presetindex>N</presetindex></presetindexplay></api>`. `N` is the **0-based position among the button presets in 60 store order**, not the slot `id`. The mr3's extra record with `id` 0 is not counted, although query 60 returns it at `<index>` 0. Seen on hardware: on an mr1 holding slots 1 to 5, `N` = 1 played slot 2 and `N` = 5 started nothing; on an mr3, `N` = 1 played slot 2 and `N` = 4 played slot 5. A store with unused slots between used ones has not been tested. The ack does not validate the value: free and out-of-range positions also reply `granted`. Playback is local to the addressed speaker; a peer named in the preset's `linkeddeviceids` is not joined. A `granted` does not mean playback started: a unit that stays `available` (query 1) afterwards, for example because the Spotify account is busy elsewhere, starts once sent transport play (31, code 6); a unit on its AUX input does not start at all. |

`linkeddeviceids` and `devicevolumes` are colon-separated lists in matching
order: lower-case Play-Fi device ids (the UDN suffix, e.g. `aabbccddeeff`, not
the AirPlay `deviceID`) and signed volumes on the `primaryvolume` scale, where
negative means attenuation. A preset saved from the physical button lists the
speakers that were grouped at the time and omits the saving unit itself; a
preset written with 61 stores the lists verbatim, including the unit itself or
ids that do not exist. **Playing the preset with 66 ignores both lists**: they
are stored metadata, not a group.

The UPnP `ListPresets` and `SelectPreset` actions are reported to return 501 (see
[PROTOCOL.md](PROTOCOL.md)). This has not been reproduced in the repository's tests, so treat it as unverified. The integration does not send them back; it reads the preset with query 60 and plays it with 66.

## Grouping and multichannel

| ID | Reply element | Risk |
| --- | --- | --- |
| 8 | `group_add_device` | Write |
| 9 | `group_remove_device` | Write |
| 10 | `group_edit_device` | Ack |
| 11 | `group_rename` | Write. No reply to a bare query, see [Renaming groups](#renaming-groups) |
| 12 | `group_delete` | Write. Deletes a saved speaker group (verified) |
| 13 | `add_multichannel` | Write. Creates a stereo pair (verified, see [Stereo pairs](#stereo-pairs)) |
| 14 | `remove_multichannel` | Write. Removes a stereo pair (verified) |
| 15 | `rename_multichannel` | Write, see [Stereo pairs](#stereo-pairs) |
| 40 | `swap_multichannel` | Write, see [Stereo pairs](#stereo-pairs) |
| 18, 19 | `service_group_add`, `service_group_remove` | Write (verified) |
| 20, 21 | `service_group_edit`, `service_group_rename` | Write |

There are two kinds of saved group, and they behave differently:

- A **speaker group** (8 to 12) is only a saved selection for the Play-Fi app.
  Saving one links nothing, and the members do not follow playback.
- A **Spotify group** (18 to 21) appears in Spotify as one Connect device.
  Casting to it from the Spotify app plays on every member, with the leader
  linking the others.

Each speaker keeps its own copy of a group, so a document goes to every member,
each time with that member's own Play-Fi id in `<deviceid>`. The speaker group
document, as the integration sends it (verified with 8 and 12 on Loewe and
Philips units), is:

```xml
<api><query>8</query><deviceid>DEVICE</deviceid><group><name>NAME</name>
<oldname>NAME</oldname><channel></channel><leader>LEADER</leader></group></api>
```

`<leader>` holds the leader's Play-Fi id on the leader and `0` on the members.
8 replies with its element. 12 takes the same document; early tests saw no
reply, while in a capture of the Play-Fi app the leader answered
`<group_delete>granted</group_delete>` (twice in one reply). The app sends 12
only to the leader, with an empty `<leader>`, so copies can stay behind on the
members:

```xml
<api><query>12</query><deviceid>LEADER</deviceid><group><name>NAME</name>
<oldname>NAME</oldname><channel></channel><leader></leader></group></api>
```

The app's 8 documents in the same capture were identical to the integration's.

The Spotify group document (18 to save, 19 to remove) is:

```xml
<api><query>18</query><deviceid>DEVICE</deviceid><servicegroup><name>NAME</name>
<oldname></oldname><servicetype>servicetype-spotify-connect</servicetype>
<leaderid>LEADER</leaderid><deviceid-000>LEADER</deviceid-000>
<deviceid-001>MEMBER</deviceid-001></servicegroup></api>
```

The `<deviceid-NNN>` list names every member, and the leader is part of it.

Changing a Spotify group's members means saving it again on the new set and
removing it from the speakers that left. Spotify keeps the old line-up until
the group is cast to again from the Spotify app; after that, new members join.
Starting the group from Home Assistant (`select_source` on the Spotify media
player) linked only the first new member in testing.

### Renaming groups

Reported by [ha-playfi](https://github.com/ak111pro/ha-playfi) from captures of the Play-Fi app, and verified on a Loewe mr3
and mr1:

- **Speaker group:** one 11 to one member, which passes it on. It is the
  document of 8 with the new `<name>`, the current name in `<oldname>`, and an
  empty `<channel>` and `<leader>`.
- **Spotify group:** 21 to every member. It is the document of 18 with the new
  `<name>` and the current name in `<oldname>`.

### Stereo pairs

A stereo pair (multichannel) is made of two speakers, one per channel. Captured
from the Play-Fi app pairing two Loewe mr3 units: 13 goes to **each** speaker
with the same document except `<channel>`, `l` for the left and `r` for the
right speaker. `<deviceid>` is empty, and the name carries both Play-Fi ids,
left first, joined with `$`:

```xml
<api><query>13</query><deviceid></deviceid><multichannel>
<name>ROOM$LEFTID$RIGHTID</name><oldname></oldname><channel>l</channel>
</multichannel></api>
```

Each speaker replies `<add_multichannel>granted</add_multichannel>`. Removing
the pair sends 14 with exactly the same two documents; each replies
`<remove_multichannel>granted</remove_multichannel>`.

[ha-playfi](https://github.com/ak111pro/ha-playfi) reports these two, verified on a Loewe mr3 and mr1:

- **15 renames:** one document to the left speaker, with its id in
  `<deviceid>`, the new full name in `<name>`, the current full name in
  `<oldname>`, and channel `l`.
- **40 swaps left and right:** one document to each speaker with its id in
  `<deviceid>` and the other fields empty. The ids in the pair's name then
  change places.

A paired speaker broadcasts `<multichannel>` with the full `<name>` and its own
`<channel>`.

### Live multiroom link

32 links and 33 unlinks a member. Both go to the **leader**, which must be
playing, and name the member's Play-Fi id inside the command's element:

```xml
<api><query>32</query><remotelink><deviceid>MEMBER</deviceid></remotelink></api>
<api><query>33</query><remoteunlink><deviceid>MEMBER</deviceid></remoteunlink></api>
```

The leader replies `<remotelink>granted</remotelink>` (or `remoteunlink`).
Verified with a Loewe mr3 leader playing Spotify and Loewe mr3 and Philips
TAW6505 members:

- Without a session on the leader (status `available`), both reply `denied`.
- With a bare `<deviceid>` instead of the wrapper, both reply `granted`, but 32
  links nothing and 33 ignores the id and drops the leader's most recently
  linked member.
- A member joins 10 to 40 seconds after 32 and then reports status `linked`
  and the leader's id in its broadcast `<linked>`; the leader stays `paired`.
  An unlink takes effect within about 10 seconds.

Whether members play along depends on the leader's source. The `<paired>`
value in the leader's broadcast shows who holds its session:

| Leader's source | `<paired>` | 32 replies | Member joins |
| --- | --- | --- | --- |
| Spotify Connect, or a preset (66 or button) | `666.666.666.666` | `granted` | Yes |
| Play-Fi app service (TuneIn) | The phone's IP | `granted` | Yes (Loewe and Philips) |
| Chromecast (default media receiver) | `11.22.33.44` | `granted` | No, not within a minute (tested twice) |
| AirPlay | `0.0.0.0` | `granted` | No, not within a minute |

Tested on Loewe mr3 leaders (Desk, Küche 2) with Loewe mr3 and Philips
TAW6505 members. Further observations:

- Pausing the leader keeps the link: the leader stays `paired`, the member
  `linked`.
- When the leader changes source (Spotify to Chromecast, Spotify to AirPlay)
  or its session ends (the Play-Fi app stops), its members drop back to
  `available`. 33 then replies `denied`, as there is no session left.
- While the leader switched to Chromecast, it refused TCP connections on 10113
  for about 45 seconds, then answered again.
- A Play-Fi app service is held by the phone (`<paired>` is its IP). No local
  query starts one: 62 to 65 are acknowledged and discarded, and presets
  written with 61 accept only Spotify.

### Starting a group from the network

The only network query that starts a preset is 66, and it plays on the local
speaker only; it does not use the preset's `linkeddeviceids` (see above). The
multiroom preset start that the physical favourite button performs is a
speaker-internal action, not a `<query>`. No single query starts a preset with
its linked members; the integration composes the group from 66, 1, 32, 56 and
31 instead (see below).

### Starting a preset group from the network

The group a physical favourite button forms can be reproduced with the queries
the integration already uses, in this order:

1. 66 starts the preset on the addressed speaker.
2. 1 is polled until it reports `paired`, so the speaker holds a session a
   link can attach to.
3. 32 (`remotelink`, member id inside `<remotelink>`) is sent to that speaker
   for each stored `linkeddeviceids` entry that is set up and not already in a
   session or another group.
4. 56 (`remotevolumes`) is sent to each member itself to set its volume; the
   preset's `devicevolumes` are on the `primaryvolume` scale and their mapping
   to a 56 level is not established, so the leader's announced `<volume>` is
   used. `<volumes>` sets the level and `<internalvolumes>` sets `<vi>`; these
   units report `<volume>` capped at 30 above that level, so a value taken from
   `<volume>` never overshoots.
5. 31 (shuffle on/off, repeat on/off) applies the stored `shufflemode` and
   `repeatmode`, about 0.5 s apart: two back-to-back transport commands lose
   the second.

This is a composition of documented queries, not one the speaker offers.

### Reading the live group

There is no query that returns the live group. Query 1 only reports the local
state (`available`, `updating`, `paired`, `linked`). The live membership is in
the UDP 10102 status broadcast: a member carries the leader's Play-Fi id in
`<linked>` (and the leader's service in `<extin>`, e.g. `Spotify`); the leader
has an empty `<linked>` and its session holder in `<paired>`
(`666.666.666.666` for a session started from a favourite button). A speaker on
its own has both empty. `777.777.777.777` also appears in `<paired>`, meaning
no usable phone address.
Membership is reconstructed by collecting announces whose `<linked>` names the
same leader; no single message lists every member.

The same broadcast lists the saved groups a speaker holds: one `<group>`
element per speaker group (with `<name>` and `<leader>`) and one
`<servicegroup>` per Spotify group (with `<name>`, `<servicetype>`,
`<leaderid>` and, not on every speaker, the `<deviceid-NNN>` members). These are the stored
definitions, not the live link.

Seen on hardware: pressing a favourite button whose preset lists
`linkeddeviceids` forms such a group within about 20 seconds. The
`linkeddeviceids` in a preset (ID 60) is the stored device list for that
preset, not the live group.

## Audio settings

| ID | Reply element | Risk | Notes |
| --- | --- | --- | --- |
| 24 | `rcn` and `dspdelay` | **Write; disruptive** | Rear-channel wireless link (RCN) configuration. The document carries `<rcn>` with `ssid`, `security`, `password`, `channel`, `timeout` and `latency`. The reply also reports the current DSP delay, which is model specific (10 on mr1, 74 on mr5, 107 on mr3). A bare query can end the active session and take the UPnP renderer down until a power cycle. Do not send it. |
| 25 to 27, 75, 77, 78 | `rcn` | Ack | RCN distance, level, `htenable` and `channelbitmask` variants. |
| 67 | `multichanneldelay` | Ack | `<multichanneldelay>` with `deviceid`, `channel` and `delayms`. |
| 69 | `audiochannel_configuration` | **Read** on mr3, **disruptive** on mr1 and mr5 | Replies `<configuration>N</configuration>` and `<result>`. On mr1 and mr5 it timed out and the speaker closed every port for a few minutes. Do not send it to mr1 or mr5. |
| 70 | `set_crossover` | Ack | `<set_crossover>N</set_crossover>`. |
| 71 | `get_crossover` | **Read** | Replies `<get_crossover>N</get_crossover>`. Returned 0 on every model tested. |
| 72 | `stereopair_attribute_balance` | Ack | `<multichannel><balance>N</balance></multichannel>`. |
| 76 | `rcn` and `htenabled` | **Write — do not poll** | Replies `<rcn><htenabled>N</htenabled></rcn>`, but a bare query is not a pure read: the same unit returned `htenabled` 0 on one call and 1 on the next, and an integration build that polled 76 every 60 s left every unit reporting 1, solo MR1s included. Treat it as toggling the home theater (rear channel) flag. No safe way to read the flag is known. |
| 34, 35, 39 | `headfi` | Ack | `<headfi>` with `deviceid`, `input` and `headphoneonly`. |
| 37 | `headfi` | **Read** | Replies the current headphone/line input, e.g. `<headfi>AUX</headfi>`; the Philips TAW6505 reports `<headfi>AUX_IN</headfi>`. Treat the value as a model-specific label. |
| 38 | `headfi` | Ack | Replied `denied`. |

The `headfi` queries belong to Play-Fi's **line-in sharing**: a speaker streams
its AUX input over Wi-Fi to other speakers (the Play-Fi app offers this). They
do not select an input, and no local query that selects Bluetooth is known.

Tested on a Loewe klang mr3 (firmware 50871009), idle, with 37 reading `AUX`:
34, 35 and 39 with
`<headfi><deviceid>ID</deviceid><input>VALUE</input><headphoneonly>0</headphoneonly></headfi>`
replied `granted` for `AUX`, `BLUETOOTH`, `BT` and a made-up value alike (the
value is not validated), and 37 kept reading `AUX`. Afterwards the speaker's
light showed the line-in share state, so one of these starts sharing; which
one, and which stops it, is not yet known. A bare 38 replied `denied`.

[ha-playfi](https://github.com/ak111pro/ha-playfi) reports the whole sequence working with a Philips TV as the source. All
of it goes to the source speaker:

1. 39 with the source's id and the input's name (`AndroidTV` on that TV).
2. 34 with an empty `<input>`, once for every member and once for the source.
3. To stop, 3 with `<source>remoteclose</source>`. For about 6 seconds after
   that, a new share is refused with `denied-cleanup`.

Verified on a Loewe mr3 sharing `AUX` to two mr1 (the replies and broadcasts; not
by ear):

- The source announces `<paired>` `888.888.888.888` and `pstate` 1, and repeats the
  `<metadata>` of whatever it played before.
- A follower announces the source's IP in `<paired>`, with an empty `<linked>` and
  `pstate` 0.
- 33 (unlink) is `granted` for a follower but does nothing. To change who plays
  along, stop the share and start it again.
- Right after a stop, 39 can be granted and the following 34 refused with
  `denied-cleanup`, so the whole sequence has to be repeated.
- Starting a share can change the followers' volumes.

The integration sends this for `share_input` and `stop_sharing`, and
[`scripts/probe_playfi.py`](../scripts/probe_playfi.py) tries it without Home
Assistant.

A speaker sharing its line-in, as the leader of a live group, announces
`pstate` 1 (playing), status `paired` with `<paired>` `0.0.0.0` (the same value
as AirPlay), and no `<metadata>` block and no `msource`; members carry its id
in `<linked>` and play along (verified with a Loewe mr3 leader and a Philips
TAW6505 member). AirPlay is told apart by its `msource` `airplay_media`.
| 16 | `audio_cue` | Ack | `<audiocue>` with an optional `<channel>`. |

## Identity and network

| ID | Reply element | Risk | Notes |
| --- | --- | --- | --- |
| 82 | `get_friendly_name` | **Read** | Replies `<get_friendly_name><response>granted</response><friendlyname>NAME</friendlyname></get_friendly_name>`. The name comes from a file written at boot, so it can be stale after a rename and can fall back to the model default. Use UPnP `description.xml` or the AirPlay `/info` plist for the current name. |
| 23 | `change_name` | Write | Renames the speaker. The document is `<api><query>23</query><application><name>NAME</name><sessionid>0</sessionid></application></api>`; the reply element is `change_name`. The handler always replies `granted` without checking the result. |
| 74 | `networkqualitysettingresponse` | Ack | `<networkqualitysetting>N</networkqualitysetting>`. |
| 73 | `connection_enable` | Ack | `<connectionenable>N</connectionenable>`. |
| 28 | `powermode` | Ack, possibly disruptive | `<powermode>N</powermode>`. |
| 22 | `stop_redist` | Write | Bare `<api><query>22</query></api>`, replies `granted`. This is the Play-Fi app's **Close zone**: the speaker ends its session, its live group is dissolved and the speakers go idle (captured from the app and seen on Loewe mr3). |

## Cast, firmware and cloud services

| ID | Reply element | Risk | Notes |
| --- | --- | --- | --- |
| 79 | `cast` | Ack | `<cast><response>granted</response></cast>`. |
| 80 | `cast` | **Read** | Replies `<cast><response>granted</response><castenable>N</castenable><castdevicereportingenable>N</castdevicereportingenable><castversion>N</castversion></cast>`. `castversion` 156 is Cast build `1.56.310669`. `-1` means not set: every tested unit reports `castdevicereportingenable` -1. |
| 81 | `cast` | Ack | `<cast><response>granted</response></cast>`. |
| 62, 63, 64, 65 | `castplaybackstart`, `castplaybackpause`, `castplaybackstop`, `castplaybackmetadata` | Ack | Accepted but discarded by the speaker; a `granted` does not mean playback changed. |
| 41 | `deviceupdate` | **Disruptive** | `<deviceupdate>` with `deviceid`, `updateuri`, `updateversion`, `updatecasturi` and `updatecastversion`. Reboots the speaker into the update path. |
| 42, 43, 44, 83 | `deviceupdate` | Ack | Update status and abort actions. Reply `<deviceupdate><response>RESULT</response><updatemode>N</updatemode></deviceupdate>`. |
| 45 to 48, 51, 58, 59 | `alexa_*` | Ack | Alexa account, locale, sound and microphone settings. |
| 49 | `musicservicelogin` | Ack | `<musicservicelogin>` with `service`, `username`, `password` and `profileid`. |
| 50 | `slingplayback` | Ack | Full now-playing record handoff. |
| 57 | `hostpowersleepmoderesponse` | **Disruptive** | `<hostpowersleepmode><enable>N</enable></hostpowersleepmode>`. `enable` 1 keeps the unit awake; `0` and `2` put it to sleep. This is not the ~10-minute auto standby. |

## Session plumbing

| ID | Reply element | Notes |
| --- | --- | --- |
| 0 | `mode` | Replies `ssl-nb`. |
| 1 | `status` | **Read.** Replies `available`, `updating`, `paired` or `linked`. `paired` means the unit holds a session, `linked` means it is a member of a multiroom group. |
| 2 | `negotiate` | |
| 3 | `cancel` | Cancels a negotiation. Document is `<api><query>3</query><source>SOURCE</source><deviceid>ID</deviceid><devicemake>MAKE</devicemake><devicemodel>MODEL</devicemodel><devicename>NAME</devicename><deviceappalias>ALIAS</deviceappalias></api>`. |
| 4 | `custom1` | Replies `?`. |
| 7 | `end` | Replies `ok`. |
| 32, 33 | `remotelink`, `remoteunlink` | Live link. See [Live multiroom link](#live-multiroom-link). |

## No reply

IDs 5, 6, 29, 30, 52 to 55 and everything from 84 up return nothing to a bare
query. 5 and 6 are unused IDs. 29 and 30 answer Alexa documents on firmware
`50871009`. The rest need parameters or are unused. "No reply" is not the same
as "no effect".

## Other interfaces

| Where | Finding |
| --- | --- |
| UPnP SCPD (`AVTransport.xml`, `RendererControl.xml`, `ConnectionManager.xml`) | The full action lists are served. Nothing beyond what [PROTOCOL.md](PROTOCOL.md) covers. |
| UPnP `QPlayQueueService.xml` | `SetNetwork` (SSID, key, auth and cipher algorithms), `QPlayAuth`, `InsertTracks`, `RemoveTracks`, `GetTracksInfo`, `GetTracksCount`, `GetMaxTracks`. Not used. |
| TCP 81 `/goform/spotifyConnect` | Only `action=getInfo` works. Any other action returns `ERROR-INVALID-ACTION`. The reply includes `clientID`, `productID`, `supported_capabilities` and `groupStatus` (`NONE`). |
| TCP 8081 | Serves cover art under `/images/airplay_media/`. Other paths give an empty reply. |
| TCP 8008 and 8009 | Cast setup and Cast v2. See [PROTOCOL.md](PROTOCOL.md). |

## Guidance

Safe to build on:

1. **Presets**: read with 60, write with 61, play with 66. 61 is Spotify-only
   and needs an existing preset before it can create one. A network-created
   slot needs one manual button activation before its button lights. Delete is
   runtime only.
2. **Read-only sensors**: 71 (crossover), 37 (headphone input), 80 (Cast
   version) and 1 (session state) answered on every model tested. 82 is not
   useful for names. 76 is not a read (see above). 1 is the only local signal
   for Spotify Connect: `paired` while the unit holds a session, which UPnP
   never shows.
3. **Saved groups**: 8 and 12 save and delete speaker groups, 18 and 19 save
   and remove Spotify groups, on every member. Only a Spotify group plays
   together, and only once it is cast to from Spotify.
4. **Live link**: 32 and 33 to a playing leader, member id inside the
   element. The live group is read from the broadcast.
5. **Stereo pairs**: 13 and 14 to both speakers, channel `l` and `r`, name
   `ROOM$LEFTID$RIGHTID`.
6. **Close zone**: a bare 22 to a speaker stops its playback and dissolves its
   live group.

Do not expose 24, 28, 41 to 44, 57, 69, 76 or 83 from an integration.

## The announce broadcast

Besides now-playing (see [PLAYFI_CONTROL.md](PLAYFI_CONTROL.md)), the UDP
announce carries `<autopower>` as a string (`on` when enabled).
It is the only way found to read the ~10-minute auto standby setting; no local
query sets it.

`<redist>` is a capability mask. Bit 37 marks a speaker with a Power Sleep
Timer and bit 38 says whether it is on. Bit 37 was not set on any unit tested
(Loewe mr1, mr3, mr5 and Philips TAW6505).
