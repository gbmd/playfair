# Blueprints

## Volume buttons join and leave a Music Assistant group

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

File: [`blueprints/automation/playfair/volume_buttons_join_music_assistant_group.yaml`](../blueprints/automation/playfair/volume_buttons_join_music_assistant_group.yaml)

## Volume buttons join and leave a live Play-Fi group

[![Import blueprint](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fgbmd%2Fplayfair%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fplayfair%2Fvolume_buttons_join_playfi_group.yaml)

The same gestures without Music Assistant, on a [live group](GROUPS.md#live-groups):
while another speaker plays (Spotify Connect, a favourite, or a Play-Fi app
service such as TuneIn), press **volume up** on an idle speaker and it joins,
as loud as the others. Turn a speaker **all the way down** and it leaves, also
the one the music was started on; the others play on, and its volume from
before comes back later. See [Leaving a group](GROUPS.md#leaving-a-group).

Create one automation per speaker and pick its Playfair media player. For a
stereo pair, add the other half as a partner in both automations. **Groups to
join** limits it to groups that hold one of the chosen speakers; left empty,
the speaker joins the biggest playing group whose music members can follow
(not Chromecast or AirPlay). Volume 0 is ignored for the first 10 seconds
after the speaker starts playing, because a speaker near 0 can briefly report
0 while a stream starts. Needs a version after 0.9.20; the options for the
volume after joining and leaving are gone, as Playfair now takes care of both.

File: [`blueprints/automation/playfair/volume_buttons_join_playfi_group.yaml`](../blueprints/automation/playfair/volume_buttons_join_playfi_group.yaml)
