# Play-Fi local protocol

Play-Fi devices exchange `<api>…</api>` XML documents encrypted with Blowfish
in ECB mode under a fixed key shared by every Play-Fi app and device. The
speaker broadcasts its state on the LAN and accepts commands over a short TCP
connection; neither requires pairing.

This is what the integration uses to read the speaker's own now-playing —
AirPlay and Spotify Connect, which no other local interface exposes — and to
control it without interrupting playback. See [PROTOCOL.md](PROTOCOL.md) for
the non-Play-Fi interfaces and [PLAYFI_QUERIES.md](PLAYFI_QUERIES.md) for the
query reference.

## Cipher and framing

- **Cipher:** Blowfish, ECB mode, 16-byte key. This is not a per-user or
  per-device secret; it is a static obfuscation key that is identical across
  installs. It lives in `const.py`.
- **Send:** take the XML, append a newline, null-pad to the 8-byte block size,
  Blowfish-encrypt, then append one `\n` delimiter.
- **Receive:** drop a trailing `\n` delimiter if present, Blowfish-decrypt, and
  read the `<api>…</api>` document, ignoring any padding after it.

## Now playing (read) — passive, no pairing

The speaker **broadcasts** an announce to `255.255.255.255:10102` every few
seconds, unprompted. Decrypting it yields:

```
<api><phoruslink><event>
  <type>msg-phorus-broadcast-device-status</type>   (or speaker-to-phone-announce-response-pulse)
  <payload>
    <deviceid/> <ipaddress/> <name/> <capricaversion/> <volume/> <pstate/>  (1 = playing, 2 = paused)
    <metadata>
      <artist/> <album/> <trackname/> <imageurl/> <msource/>  (airplay_media, spotify_media, …)
      <station/>
      <transportcontrols> … PLAY_PAUSE / NEXT / PREVIOUS, each with <enabled> … </transportcontrols>
    </metadata>
    …
  </payload>
</event></phoruslink></api>
```

The integration binds UDP `10102`, keeps only the datagrams sent from the
speaker's address (anything on the LAN can send to this port), and surfaces the
metadata and transport state for the speaker's own sessions: AirPlay
(`airplay_media`) and Spotify Connect (`spotify_media`), and any other service
the speaker announces, handled generically (the display name is derived from
the `msource` value, e.g. `tidal_media` → Tidal). For Spotify Connect,
`<imageurl>` is the Spotify CDN cover. This is read-only and never interrupts
playback.

Now and then the speaker sends a status frame without the `<metadata>` block,
mostly around source changes. The integration keeps the last full state through
such a frame unless they continue for several seconds.

## Control — a short TCP exchange, no pairing

Open a TCP connection to the speaker on port `10113`, send one encrypted
document, read the `granted` reply, close. The commands the integration
sends are listed in [PLAYFI_QUERIES.md](PLAYFI_QUERIES.md); the two below are
the controls:

| Purpose | Document |
| --- | --- |
| Transport | `<api><query>31</query><transport>C</transport></api>` |
| Volume | `<api><query>56</query><remotevolumes><deviceids>ID:</deviceids><volumes>V:</volumes><internalvolumes>IV:</internalvolumes></remotevolumes></api>` |

Transport code `C`: `0` shuffle-on, `1` shuffle-off, `2` repeat-on, `3`
repeat-off, `4` previous, `5` next, `6` play, `7` pause. For volume, `V` is the
target level or `255` to mute; `IV` is the current internal volume.

## Multiroom grouping

Live multiroom membership is not changed by any `<query>` on 10113. Queries
8/9 and 18–21 only edit stored group definitions, and 32/33 reply `denied`
without effect. The Play-Fi app forms and ends live groups over a separate,
persistent mutual-TLS session on TCP `10109`, which requires a Phorus client
certificate. The integration does not implement that channel; group playback
is left to something like Music Assistant. The live membership can still be
read from the broadcast (see
[PLAYFI_QUERIES.md](PLAYFI_QUERIES.md#reading-the-live-group)).

## What is and isn't used

- The integration uses the UDP broadcast for now-playing and TCP/10113 for
  transport control of an active AirPlay or Spotify Connect session, for
  reading, writing and playing presets, and for slow-polled read-only
  settings. Query 76 is never sent: it changes the home theater flag it
  reports. Speakers cope badly with two control connections at once, so the
  integration makes them one after the other per speaker. A reply can span several
  frames (the preset store sends one per preset), so replies are decrypted
  block by block and split where a document ends. Master
  volume is set through the Cast receiver (the speaker's real volume), so the
  Play-Fi volume command is implemented but not relied on.
- Cover art comes from the announce's `<imageurl>`. A relative path is resolved
  against the speaker's HTTP server on port `8081` and Home Assistant proxies
  the image. The proxy only fetches images from the speaker itself or a public
  address, because the URL is unauthenticated.
- For AirPlay `<imageurl>` is unreliable: it can be empty for many tracks,
  arrive about 2.5 s late, or go empty again on the same track. The speaker
  still has the picture: port `8081` serves the current one under any file name
  under `/images/airplay_media/`, and it matches the track when the announce
  has no URL. The picture usually changes at about the time of the announce for
  a new track, so the integration names the file after the track and waits 2 s
  after a track change before fetching. A track that really has no artwork
  would show the previous one.
- Ports `10109` and `21100` are mutual-TLS services that require a Phorus
  client certificate and do not answer `<api><query>` documents. The
  integration uses neither.

## Code

- `playfi.py` — pure cipher, framing, message builders, announce parser
  (`PlayFiState`). Unit-tested against real captured frames in
  `tests/test_playfi.py`.
- `playfi_client.py` — the UDP listener and the TCP control calls.
