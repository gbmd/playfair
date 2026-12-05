# Dashboard cards

The integration includes four cards. They load automatically, with no resource
to add, and appear in the card picker.

| Card | Shows |
| --- | --- |
| `custom:playfair-player-card` | Cover art, transport controls, progress and volume |
| `custom:playfair-mini-card` | Compact now playing with play/pause, next and volume |
| `custom:playfair-status-card` | Source, Cast and AirPlay connections, Play-Fi session, presets and firmware |
| `custom:playfair-presets-card` | The presets stored on the speaker; tap one to play it |

```yaml
type: custom:playfair-player-card
entity: media_player.loewe_klang_mr3
```

All four accept an optional `name`. The presets card accepts
`show_details: false` to show only the preset names, and `show_sync: false`
to hide its **Copy to all speakers** button, and `show_save: false` to hide
its **Save to a button** panel (what Spotify plays now, or a pasted Spotify
link, saved to button 1 to 5). The player and mini cards accept
`show_volume: false`, and the player card accepts `show_progress: false`.
Controls only appear when the current source supports them.
