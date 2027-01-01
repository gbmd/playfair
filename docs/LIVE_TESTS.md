# Live tests

How to try the multiroom features on real speakers, with the results so far.

**Run of 1 January 2027:** Loewe mr3 (A) with an mr1 (B), and a second mr1 for
sharing, on firmware 508.7.1.009 and Home Assistant 2026.12.2. Nobody was there to
listen, so every result comes from the speakers' replies and broadcasts.
**Still open:** whether the line-in is heard on all speakers and in sync, left and
right by ear, music on a stereo pair, and group volume in a Spotify group.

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
| 1.1 | Restart with the branch | All speakers load, no errors, existing entity ids unchanged | Pass |
| 1.2 | Look at the new numbers | Sync delay shows a value, share is 100 %, group volume is unavailable without a group | Pass |
| **2** | **Volume and delay** | | |
| 2.1 | Set A to 12 %, then 15 % | Works as before (Cast); the speaker follows | Not run alone; Cast volume worked throughout |
| 2.2 | Set A to 12 with query 17: `playfi_debug` on A with `<api><query>17</query><remotevolume><volume>12</volume><volumeinternal>12</volumeinternal></remotevolume></api>`, or `probe_playfi.py volume A 12 --send` | Granted, and the next broadcast reports 12. Cast normally takes the volume, so Home Assistant alone does not exercise query 17 | Pass. 12 is reported as 13: the speakers have about 30 volume steps |
| 2.3 | Set A's sync delay to 100, then back | Granted, and the number follows both times | Pass |
| **3** | **Group volume** | | |
| 3.1 | Play Spotify on A, join B | Group volume on A becomes available | Not run with Spotify, see 5.2 |
| 3.2 | Share of B to 50 % | Only B gets quieter | Pass, in a line-in share |
| 3.3 | Group volume of A to 16 % | A at 16 %, B at 8 % | Pass, in a line-in share (20 % and 10 %) |
| 3.4 | Share of B back to 100 %, unjoin | B returns to A's level, group volume is unavailable again | Not run |
| **4** | **Saved groups and stereo pair** | | |
| 4.1 | `create_group` "Test", A and B | Both report it | Pass |
| 4.2 | `rename_group` to "Test 2" | Both report the new name, none the old | Pass |
| 4.3 | `delete_group` "Test 2" | Gone from both | Pass |
| 4.4 | 4.1 to 4.3 with `spotify: true` | The same | Pass |
| 4.5 | `create_stereo_pair` "Test room" | A pair player appears within 30 seconds | Pass, also with two different models |
| 4.6 | Play something, set the pair to 12 % and mute it | Both speakers follow; the pair shows the track | Volume and mute pass on both; no music played |
| 4.7 | `rename_stereo_pair` to "Test room 2" | Both report it, same pair player | Pass |
| 4.8 | `swap_stereo_pair`, twice | Left and right change places by ear, then back; same pair player | Pass once, by the broadcast; not by ear |
| 4.9 | `remove_stereo_pair` on the pair player | Both report no pair; the player goes away after about 30 seconds | Pass |
| **5** | **Line-in sharing** | | |
| 5.1 | `share_input` on A with B | B plays A's line-in. Note what both broadcast in `linked`, `paired` and `extin` | Pass by broadcast; not by ear |
| 5.2 | Look at the players and the groups sensor | A shows `Line in`, B is in its group, group volume works | Pass after a fix |
| 5.3 | `share_input` again with the same speakers | A short gap, then both play in sync | Pass after a fix |
| 5.4 | `stop_sharing` | Both go idle within about 10 seconds | Pass |
| 5.5 | `join` and `unjoin` a speaker during a share | The share restarts with the new list | Pass after a fix |
| 5.6 | Play Spotify on A | Normal playback still works | Not run |

## Leaving a group

Not run yet; only tried with simulated speakers. Someone has to listen. Use
three speakers: A starts the music from Spotify, B and C join it.

| # | Do | Expect | Result |
| --- | --- | --- | --- |
| 6.1 | `unjoin` A | A is silent at once; B and C play on without a gap; A shows idle | |
| 6.2 | `join` on B with A | A is back at once, at its old volume | |
| 6.3 | With A off, `unjoin` C, then `join` C on B within a few seconds | C plays again, as loud as B, and still does 10 seconds later | |
| 6.4 | With A off, move the volume slider in the Spotify app | Note whether it moves A | |
| 6.5 | With A off, pause for 5 minutes, then play | B and C play, A stays off. Try it overnight too | |
| 6.6 | With A off, `unjoin` B and C | The music pauses, and A's volume returns without a sound | |
| 6.7 | Turn A and B to 0, wait 10 seconds, turn B up | The music pauses, then goes on on B only | |
| 6.8 | With A off, end the session (play something on a phone) | Every volume is as before the group | |
| 6.9 | With A off, restart Home Assistant | The music plays on, A still shows idle | |
| 6.10 | With the blueprint and A and C as a pair: turn C down by its buttons, then up | Both leave, B plays on; both return | |

## After

Restore volumes, sync delays and shares, delete the test groups, turn off debug
logging, and check that every speaker is available and the saved groups match
the list from before.
