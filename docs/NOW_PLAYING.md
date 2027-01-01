# Now playing and control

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
master volume. Without Cast, the volume is set over Play-Fi, then UPnP; mute
falls back to UPnP. See [AirPlay](#airplay) and
[Spotify Connect](#spotify-connect) for how those two work and what they need.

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
[PLAYFI_CONTROL.md](PLAYFI_CONTROL.md).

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
