# Setup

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

## Other Play-Fi devices

Only devices on the [supported devices list](../README.md#supported-devices)
are discovered automatically. Any other Play-Fi
device can still be added by hand (**Add integration**, then enter its IP
address), and shows a Repairs notice that its support is experimental.

### Experimental discovery

Turn on **Discover other Play-Fi devices (experimental)** in the options of
any configured speaker, and Home Assistant also offers Play-Fi devices that are
not on the list. The option takes effect the next time such a device announces itself,
at the latest after a restart. If you try one, please open an issue with its
diagnostics download so it can be added. How a device gets onto the list is
described in [ADDING_A_DEVICE.md](ADDING_A_DEVICE.md).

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
