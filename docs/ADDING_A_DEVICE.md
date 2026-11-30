# Adding a Play-Fi device

The integration was written against the Loewe klang mr3. Other Play-Fi devices
use the same platform, but brands differ in which interfaces they ship (Cast,
AirPlay, presets, inputs) and in model-specific values. This is the path a new
device takes from *unknown* to *tested*.

## 1. Identify it

Every Play-Fi device announces itself over SSDP as a Phorus renderer, so
discovery alone cannot tell brands apart. The catalog in
[`devices.py`](../custom_components/playfair/devices.py) matches on the
AirPlay `/info` plist instead:

```bash
curl -s http://<speaker-ip>:7000/info -o info.plist
python3 -c "import plistlib; d = plistlib.load(open('info.plist', 'rb')); print(d.get('manufacturer'), d.get('model'))"
```

On the klang mr3 this prints `LOEWE MR3_GC`, on the Philips TAW6505
`Philips W6505_GC`. The same two values appear in the
speaker's Play-Fi broadcast as `partnerid` and `productid`.

If the device has no AirPlay, `/info` does not answer and the device stays
unknown. Identifying it from the Play-Fi broadcast instead is the next piece of
work this would need.

## 2. Add it as in progress

Add an entry to `DEVICES` with `support=Support.IN_PROGRESS`, the manufacturer
and model values from step 1, and a row in the README's supported devices
table (a test checks that every entry is listed). The device is then discovered
automatically and still shows the experimental Repairs notice.

## 3. Record fixtures

The tests replay recorded responses, so a new device needs its own:

- `description.xml` from its UPnP renderer (usually port 49152)
- the AirPlay `/info` plist (port 7000), if it has AirPlay
- `/setup/eureka_info` (port 8008), if it has Chromecast built-in
- a decrypted Play-Fi announce: download the diagnostics while something plays;
  the `playfi` block shows what the broadcast carries

Put them under `tests/fixtures/<brand>_<model>/` and remove serial numbers,
MAC addresses and IPs first (use the `192.0.2.0/24` documentation range).

## 4. Verify the features

Go through the features table at the top of the README for each source the
device supports, and note which work, which don't and which don't apply. The
integration's [Play-Fi query reference](PLAYFI_QUERIES.md) lists which control
queries are verified safe; don't send any other query to a new device, since
some are disruptive on the mr3 and may be worse elsewhere.

Model-specific differences belong in the `DeviceModel` entry rather than in
`if brand == …` checks spread through the code. `preset_buttons=False` is one:
a speaker without preset buttons can never get a first preset, so the preset
actions, the presets card and shared favourites leave it out.

## 5. Mark it tested

Once the features are verified and the fixtures are under test, change the
entry to `Support.TESTED` and update its README row. The Repairs notice then
disappears for that model.
