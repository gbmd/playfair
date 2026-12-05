# Moving from loewe_klang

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
