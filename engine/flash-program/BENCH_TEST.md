# The first real use of samson_flash.bin

On a spare ECU, on the bench, never first in a car. **Steps 1 to 3 change nothing in the flash. Step 4 only writes to the
unused sector. Steps 5 to 7 are the ones that can leave the ECU dead.** If a step fails: stop, save the report, and
disconnect the power for a minute, but in steps 5 to 7 only after **Finish the write** did not help.

**You need** an ECU you can afford to lose, a bench programmer with a good read of its chip (the way back), a supply of
12 to 14 volts that nothing else hangs on, and the X3. Keep the computer on its charger. Open Samson and click **Turn on
flashing…** in Read. If there is no such button, your copy has the other flash program too: then start it from source, with
`SAMSON_OWN_PROGRAM=1 npm run dev`. The first lines of each report have to say that Samson uses its own flash program.

| | Do this | It is good if | This tests |
|---|---|---|---|
| 1 | Read: **Identify**. Five times | the report has `7d 00 53 01 00 00 00` and `7d 01 00 01 22 58`, and the ECU answers again the next time without a power cycle | that it starts, answers, and restarts the ECU |
| 2 | Read: **Read ECU…**, twice | both files are the same, and the same as the read of the bench programmer | long answers, 200 ms each, for 6 minutes |
| 3 | Look at the last `7d 00 53 01 ff dd dd` in each report | `ff` is 00 and `dd dd` stays near 0 | faults, and damaged messages |
| 4 | Change one cell in Tune. Flash: **Prepare the flash**, wait ten minutes, **Cancel**. Read all of it again | the calibration is the old one, and the ECU answers without a power cycle | erasing, programming, watchdogs while idle |
| 5 | Prepare again, **Write to the ECU**, read all of it again | only the change is there, and nothing was tried twice (`again` in the report) | the copy |
| 6 | Flash: **Put a calibration back…**. Then steps 5 and 6 ten more times | the same every time | whether it was luck |
| 7 | Prepare, and pull the USB plug while it copies to the spare sector, not before: while the program is still being loaded, only a minute without power brings the ECU back. Plug it in and prepare again. Another time, pull it while it writes, plug it in, **Finish the write** | the ECU ends up with a whole calibration, without a power cycle | a cable that fails |

**Over an OBDLink** only reading works, so steps 1 to 3 do, with nothing at risk. Connect: **Test cable** has to say that it
can read an ECU. A full read takes about 18 minutes. The report does not have the line with `7d 01`, because over an
adapter Samson never asks for the chip. This is also the first real test of the code that talks to the adapter
(`../pcm_tuner/serial_adapter.py`). Good signs: no `NO DATA` after the first seconds, and `35 00 02 00` in the read
requests until the end. If the size there goes down to `01 00` or less, the adapter does not pass on long answers.

## What the simulator can't show

| Unknown | What was assumed, and why | You would see |
|---|---|---|
| **How long the chip takes** | 1 second for an erase, at most 8 (data sheet). In the report: the time from `3d 05` to `7d 05`, and from `3d 07` to `7d 07`, which adds up to a second | above 5 seconds: an old chip. Above 9 the app stops waiting; the ECU still finishes, and **Finish the write** picks it up |
| **The watchdogs** | both are fed at least every 1.3 ms. The author's read-only program got away with 26 ms, but it never erased anything | the ECU is back on its own software in the middle of a step: no answers at high speed, and a new session starts from the beginning. In step 5 that would be the end of the calibration, so step 4 has to be clean first |
| **The J1850 controller** | room for 11 bytes to send, hears its own messages, marks them. From the ECU's own software; there is no data sheet | short answers work and long ones don't, or every second message gets lost |
| **Noise on the bus** | none | `dd dd` goes up. In the simulator, 3 lost messages in 100 were no problem. On a quiet bench there should be none |
| **The supply** | steady | the ECU restarts when the erase begins. Look at the voltage in the report |

If step 1 gets no answer at all, nothing is lost: the program did not start or can't send, and the flash is as it was.

It has proven itself after steps 1 to 7 on the bench and one flash in a car. Then Samson can do without the button.
