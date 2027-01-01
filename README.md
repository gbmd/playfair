# Playfair — local control of DTS Play-Fi speakers for Home Assistant

Playfair is a custom Home Assistant integration for **DTS Play-Fi** speakers,
starting with the **Loewe klang** series. It shows what is playing, from any source,
and lets you control the speaker much like the Play-Fi app does, over your
local network.

> Formerly *Loewe klang (DTS Play-Fi)*, domain `loewe_klang`. See
> [Moving from loewe_klang](docs/MIGRATION.md).

> This is an independent community project. It is not affiliated with,
> endorsed by or supported by Loewe, DTS, Xperi or Phorus. Product names are
> used only to describe which devices it works with.

## Supported devices

| Brand | Model | Status | Notes |
| --- | --- | --- | --- |
| Loewe | klang mr3 | ✅ Tested | Reference device |
| Loewe | klang mr1 | ✅ Tested | |
| Loewe | klang mr5 | ✅ Tested | |
| Loewe | klang (other models) | 🟡 Expected | Same platform as the mr3; reports welcome |
| Philips | TAW6505 | ✅ Tested | No preset buttons, so no presets |

Other Play-Fi devices can be added by IP address; their support is
experimental. See [Adding a device](docs/ADDING_A_DEVICE.md).

## What you get

- **One media player** that follows the active source (Chromecast, DLNA,
  AirPlay, Spotify Connect, Play-Fi services), with the controls that source
  allows. [Details](docs/NOW_PLAYING.md)
- **Presets:** play, save and sync the speaker's favourite buttons.
  [Details](docs/PRESETS.md)
- **Multiroom:** live groups, saved groups, stereo pairs and line-in sharing.
  [Details](docs/GROUPS.md)
- **Dashboard cards** and **volume-button blueprints**.
  [Cards](docs/DASHBOARD_CARDS.md), [blueprints](docs/BLUEPRINTS.md)
- **Sensors and maintenance:** firmware, speaker health, power-cycling and
  diagnostics. [Details](docs/ENTITIES.md)

## Installation

1. In HACS, open **Custom repositories** and add this repository's URL with the
   category **Integration**.
2. Install **Playfair (DTS Play-Fi)** and restart Home Assistant.
3. Confirm the discovered speaker under **Settings → Devices & services**, or
   choose **Add integration → Playfair** and enter its IP address.

Without HACS, copy `custom_components/playfair` into
`config/custom_components/` and restart. See [Setup](docs/SETUP.md) for
discovery of other brands, address changes and duplicate Cast or DLNA entries.

## Before you start

- **Network:** Home Assistant must receive UDP broadcasts on port 10102 from
  the speaker and reach it on TCP port 10113. Home Assistant OS and host
  networking work as they are; bridged Docker or VM networks don't receive the
  broadcast.
- **Trusted LAN only:** the speaker's protocols have no authentication.
  [Security](docs/SETUP.md#security)
- **Not supported:** input switching and EQ.
  [All limitations](docs/LIMITATIONS.md)

## More

[Development](docs/DEVELOPMENT.md) ·
[Network interfaces](docs/PROTOCOL.md) ·
[Play-Fi protocol](docs/PLAYFI_CONTROL.md) ·
[Control queries](docs/PLAYFI_QUERIES.md)

## Contributors

- [lassi](https://github.com/lassihi)
- [gbmd](https://github.com/gbmd)

Thanks to [ak111pro](https://github.com/ak111pro), whose
[ha-playfi](https://github.com/ak111pro/ha-playfi) worked out the Play-Fi
queries behind line-in sharing, sync delay, per-speaker volume, renaming groups,
and renaming and swapping stereo pairs.

## License

[MIT](LICENSE). Based on
[loewe-klang-integration](https://github.com/lassihi/loewe-klang-integration) by
Lassi Hirvonen.
