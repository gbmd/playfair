# Live tests

Everything here passes with simulated speakers and has not been tried on a real
Loewe speaker. Mark a result in the last column, and remove "not verified" from
the docs for what passes.

## Before

- Nobody is using the speakers, and no automation or Music Assistant starts
  music on them during the tests.
- Write down each speaker's volume, sync delay, stereo pair and saved groups.
- Set every test speaker to a low volume (10 to 15 %).
- Install the branch and restart Home Assistant. To go back, install the last
  release and restart again.
- Turn on debug logging for `custom_components.playfair`. The log then shows
  every document sent and the reply to it. Turn it off afterwards: it contains
  addresses and track names.

Use two speakers of the same model, A and B, with a source on A's line-in for
part 5. After each step, wait 10 seconds for the broadcast before judging it.
Stop if a speaker stops answering, and do not go on until it is back.

## Tests

| # | Do | Expect | Result |
| --- | --- | --- | --- |
| **1** | **Start** | | |
| 1.1 | Restart with the branch | All speakers load, no errors, existing entity ids unchanged | |
| 1.2 | Look at the new numbers | Sync delay shows a value, share is 100 %, group volume is unavailable without a group | |
| **2** | **Volume and delay** | | |
| 2.1 | Set A to 12 %, then 15 % | Works as before (Cast); the speaker follows | |
| 2.2 | Set A to 12 with query 17: `playfi_debug` on A with `<api><query>17</query><remotevolume><volume>12</volume><volumeinternal>12</volumeinternal></remotevolume></api>`, or `probe_playfi.py volume A 12 --send` | Granted, and the next broadcast reports 12. Cast normally takes the volume, so Home Assistant alone does not exercise query 17 | |
| 2.3 | Set A's sync delay to 100, then back | Granted, and the number follows both times | |
| **3** | **Group volume** | | |
| 3.1 | Play Spotify on A, join B | Group volume on A becomes available | |
| 3.2 | Share of B to 50 % | Only B gets quieter | |
| 3.3 | Group volume of A to 16 % | A at 16 %, B at 8 % | |
| 3.4 | Share of B back to 100 %, unjoin | B returns to A's level, group volume is unavailable again | |
| **4** | **Saved groups and stereo pair** | | |
| 4.1 | `create_group` "Test", A and B | Both report it | |
| 4.2 | `rename_group` to "Test 2" | Both report the new name, none the old | |
| 4.3 | `delete_group` "Test 2" | Gone from both | |
| 4.4 | 4.1 to 4.3 with `spotify: true` | The same | |
| 4.5 | `create_stereo_pair` "Test room" | A pair player appears within 30 seconds | |
| 4.6 | Play something, set the pair to 12 % and mute it | Both speakers follow; the pair shows the track | |
| 4.7 | `rename_stereo_pair` to "Test room 2" | Both report it, same pair player | |
| 4.8 | `swap_stereo_pair`, twice | Left and right change places by ear, then back; same pair player | |
| 4.9 | `remove_stereo_pair` on the pair player | Both report no pair; the player goes away after about 30 seconds | |
| **5** | **Line-in sharing** | | |
| 5.1 | `share_input` on A with B | B plays A's line-in. Note what both broadcast in `linked`, `paired` and `extin` | |
| 5.2 | Look at the players and the groups sensor | A shows `Line in`, B is in its group, group volume works | |
| 5.3 | `share_input` again with the same speakers | A short gap, then both play in sync | |
| 5.4 | `stop_sharing` | Both go idle within about 10 seconds | |
| 5.5 | Play Spotify on A | Normal playback still works | |

## After

Restore volumes, sync delays and shares, delete the test groups, turn off debug
logging, and check that every speaker is available and the saved groups match
the list from before.
