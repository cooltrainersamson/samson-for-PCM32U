| Samson's own flash program: it runs inside a Delphi PCM-32U, and reads and writes its flash.
|
| Copyright (c) 2026 cooltrainersamson. MIT License, see ../../LICENSE. README.md says where the knowledge about the
| hardware came from. Nothing in here is taken from another flash program.
|
| stage1.s puts it at 0xFF8000 in the ECU's RAM and starts it. From then on the ECU's own software is gone, and this
| never goes back to it: the way out is message 20, which lets the watchdogs restart the ECU. Without that it stays
| for as long as there is power. An ECU with half a calibration can't start, but it can still be given a whole one.
|
| It answers these messages, from tester F0 only, at the speed the bus has when it is started. Samson uses the high one,
| 41.6 kbit/s, because the normal one, 10.4, takes four times as long:
|
|     3D 00                                        who it is       7D 00 53 <version> <faults> <damaged messages, 2>
|     3D 01                                        flash chip      7D 01 <maker, 2> <device, 2>
|     3D 02 <size, 3> <address, 3>                 CRC-32          7D 02 <size, 3> <address, 3> <crc, 4>, or 7D FF: ask again
|     3D 05 <address, 3>                           erase a sector  7D 05 00
|     3D 07 <to, 3> <from, 3> <size, 3>            copy            7D 07 00
|     35 00 <size, 2> <address, 3>                 read            36 01 <size, 2> <address, 3> <data> <sum, 2>
|     36 00 <size, 2> <address, 3> <data> <sum, 2> program         76 00 73
|     36 44 (the same)                             only try that   76 44 73
|     20                                           restart         60
|
| What it refuses it answers with 7F <mode> <what it was about> <reason>. If the flash chip fails, the answer to 3D 05
| and 3D 07 is 7D <mode> <what went wrong> <address, 3>. The reasons and the failures are listed below.
|
| What keeps an ECU safe, whatever the tester asks for:
|
|   * Two sectors may change, and nothing else: CAL, 0x8000-0xFFFF, with the calibration, and SPARE, 0xE0000-0xEFFFF,
|     which no known software uses. One routine erases and one programs. Both look at the address themselves, right
|     before they write to the chip.
|   * It changes nothing before 3D 01 has shown an Am29F800BB. The other version of this chip, the BT, has its
|     sectors in other places: there, erasing 0x8000 takes the boot sector along.
|   * CAL is copied from SPARE and from nowhere else. The CRC of the copy in SPARE must have been asked for since it
|     last changed, and it must not be mostly blank.
|   * Every word is compared after it was programmed, every block before it is confirmed, and the whole calibration
|     after it was copied.
|   * Once CAL was erased, it does not restart the ECU before a whole calibration is in there again.
|   * The flash takes writes only while a command is being given, a few microseconds at a time.
|   * It checks itself when it starts. If it did not arrive whole, the ECU restarts, or at worst stays silent until its
|     power is cut. It checks itself again before every erase, in case the damage made it skip the first time.
|   * A message counts only if it arrived undamaged, whole, and exactly as long as it should be.
|
| Build it with build.py. All jumps and references are relative, so it needs no linker.


| ---- the flash chip: Am29F800BB, 1 MB in 16-bit words --------------------------------------------------------------

    .equ    CAL,          0x008000      | sector SA3, the calibration that the ECU runs on
    .equ    CAL_SIZE,     0x008000
    .equ    SPARE,        0x0E0000      | sector SA17, not used by the ECU
    .equ    SPARE_SIZE,   0x010000
    .equ    FLASH_END,    0x100000
    .equ    CHIP,         0x00012258    | maker 01 (AMD), device 2258. The BT version is 22D6
    .equ    BLANK_MAX,    0x1000        | a copy with more blank words than this is none. Calibrations have about 300

    .equ    ERASE_POLLS,  1000000       | give up after this many looks: more than 8 seconds, the longest an erase takes
    .equ    WORD_POLLS,   200           | the same for a word: more than 500 microseconds

| ---- registers -----------------------------------------------------------------------------------------------------
|
| Four address registers never change: a3 = WORK, a4 = COP, a5 = SIM, a6 = DLC.

    .equ    COP,          0x00FFC000    | the chip with the second watchdog
    .equ    TOGGLE,       6             |   its bit 7 has to go up and down again, all the time

    .equ    SIM,          0x00FFFA00    | the processor's system integration module
    .equ    SWSR,         0x26          |   first watchdog: 55, then AA
    .equ    CSORBT,       0x4A          |   chip select that reads the flash
    .equ    CSOR0,        0x4E          |   chip select that writes to it
    .equ    READ_ONLY,    0x6820        |     what the first one always is
    .equ    WRITE_ON,     0x7020        |     the second one, while a command is given
    .equ    WRITE_OFF,    0x6020        |     and at all other times

    .equ    DLC,          0x00FFF600    | the J1850 controller. The word at its start is its configuration
    .equ    FAST,         11            |     in which this bit is high speed
    .equ    COMMAND,      0x0C          |   what to do with the byte that is written to SEND next:
    .equ    SEND,         0x0D
    .equ    FIRST,        0x14          |     it starts a message
    .equ    MIDDLE,       0x04          |     it goes on
    .equ    LAST,         0x0C          |     it ends. The controller adds the check byte
    .equ    NOTHING,      0x00          |     nothing
    .equ    GIVE_UP,      0xE0          |     forget everything that is not sent yet
    .equ    STATUS,       0x0E          |   bits 7-5: what RECEIVED holds. 0 nothing, 1-4 a byte, 5-7 the end of a message
    .equ    RECEIVED,     0x0F          |   bits 1-0: the 11 bytes of room for sending. 0 empty, 3 full

    | What RECEIVED gives at the end of a message: bits 7 and 6 for a damaged one (3 in bits 1-0: a break), and 3 in
    | bits 5-4 for one of our own, which the controller hears too.

    | The same status register. The processor has only 24 address lines, so FFFFF60E and 00FFF60E are one place, and the
    | ECU's own software uses this address. The simulator in ../pcm_tuner/sim.py does not count it as waiting for a
    | message. That is right: it is used while there is something else to do.
    .equ    STATUS_BUSY,  0xFFFFF60E

    .equ    SEND_POLLS,   20000         | give up after this many looks: about a quarter of a second
    .equ    PAUSE_POLLS,  400           | about 4 milliseconds. Within a message there is never more than 1 at normal speed

| ---- RAM -----------------------------------------------------------------------------------------------------------

    .equ    RAM,          0x00FF8000    | all of it: 16 KB. The program is at its start
    .equ    RAM_END,      0x00FFC000
    .equ    VECTORS,      0x00FF9000    | where the processor finds out what to do about an exception, 1 KB
    .equ    CRC_TABLE,    0x00FF9400    | 1 KB
    .equ    WORK,         0x00FF9800    | everything below
    .equ    STACK,        0x00FFA800    | downwards

    .equ    MESSAGE,      0             | the message that came in
    .equ    TARGET,       1             |   to
    .equ    SOURCE,       2             |   from
    .equ    MODE,         3             |   what it wants
    .equ    TYPE,         4             |   and which kind of that
    .equ    DATA,         10            |   35 and 36: after the size (2) and the address (3)
    .equ    MESSAGE_MAX,  128           |   the longest one we know has 76 bytes

    .equ    CHIP_OK,      128           | FF: 3D 01 has found the right chip
    .equ    COPY_SEEN,    129           | FF: the CRC of the copy in SPARE was asked for, and it did not change since
    .equ    MIDWAY,       130           | FF: the last byte that was thrown away was not the last of its message
    .equ    FAULTS,       131           | how often something happened that never should
    .equ    CAL_OPEN,     132           | OPEN: CAL was erased, and there is no whole calibration in it yet. 0: there is
    .equ    OPEN,         0x4F50454E    |   nothing that memory could hold by chance
    .equ    DAMAGED,      136           | how many messages arrived damaged, 2 bytes
    .equ    SPEED,        138           | how the bus controller was set when we started, 2 bytes
    .equ    CRC_SIZE,     140           | the CRC we are working on: its range,
    .equ    CRC_FROM,     144
    .equ    CRC_LEFT,     148           |   how much of that is left,
    .equ    CRC_AT,       152           |   where to go on,
    .equ    CRC_NOW,      156           |   and with what
    .equ    WORK_END,     160
    .equ    ANSWER,       256           | the answer: up to 10 + 1024 + 2 bytes

| ---- reasons and failures ------------------------------------------------------------------------------------------

    .equ    NO_SUCH_MODE,   0x11        | after 7F. These are codes of SAE J2190. The ECU's own software uses them too
    .equ    BAD_FORMAT,     0x12        |   no such type, or the message has the wrong length
    .equ    NOT_NOW,        0x22        |   something has to be done first: 3D 01, an erase, the CRC of the copy
    .equ    OUT_OF_RANGE,   0x31        |   not a range or a sector for this
    .equ    NOT_THERE,      0x42        |   nothing may be programmed at this address
    .equ    NOT_THAT_MANY,  0x43        |   1 to 32 whole words can be programmed at once
    .equ    ABORTED,        0x72        |   the chip did not take it
    .equ    WRONG_COUNT,    0x75        |   the message does not hold as many bytes as it says
    .equ    WRONG_TYPE,     0x76        |   36 knows types 00 and 44. 80, which starts code, is refused
    .equ    WRONG_SUM,      0x77

    .equ    GAVE_UP,        1           | after 7D 05 and 7D 07: the chip says that it failed
    .equ    TOO_SLOW,       2           |   it did not finish
    .equ    NOT_BLANK,      3           |   it says it erased the sector, but it is not blank
    .equ    DIFFERS,        4           |   it says it programmed a word, but it is another one
    .equ    COPY_DIFFERS,   5           |   the calibration is not what SPARE holds
    .equ    NEVER,          15          |   not one of our two sectors. Can't happen, that is checked before


| ==== start =========================================================================================================

    .text
    .global start
start:
    moveq   #0, %d6                     | for the first time
    bra.s   set_up

| Something happened that never should: an unknown instruction, an address that does not exist. Start over, but don't
| restart the ECU, because its calibration may not be whole.
fault:
    moveq   #1, %d6

set_up:
    move.w  #0x2700, %sr                | no interrupts, ever: the ECU's software that would handle them is gone
    lea     STACK, %sp
    lea     WORK, %a3
    lea     COP, %a4
    lea     SIM, %a5
    lea     DLC, %a6
    bsr     flash_off
    bsr     feed

    tst.b   %d6
    bne.s   2f
    lea     (CHIP_OK,%a3), %a0
    moveq   #(WORK_END-CHIP_OK)/4-1, %d0
1:  clr.l   (%a0)+
    dbra    %d0, 1b
    move.w  (%a6), (SPEED,%a3)
    bra.s   3f

2:  addq.b  #1, (FAULTS,%a3)
    sf      (CHIP_OK,%a3)               | ask for everything again, but remember CAL_OPEN
    sf      (COPY_SEEN,%a3)
    sf      (MIDWAY,%a3)
    clr.l   (CRC_LEFT,%a3)
    move.b  #GIVE_UP, (COMMAND,%a6)     | half an answer is none
    move.b  #0, (SEND,%a6)
    bsr     settle

3:  lea     CRC_TABLE, %a0              | the CRC of every byte
    moveq   #0, %d2
4:  bsr     feed
    move.l  %d2, %d0
    ror.l   #8, %d0
    moveq   #7, %d1
5:  add.l   %d0, %d0
    bcc.s   6f
    eor.l   #0x04C11DB7, %d0
6:  dbra    %d1, 5b
    move.l  %d0, (%a0)+
    addq.b  #1, %d2
    bne.s   4b

    bsr     intact
    beq.s   7f
    cmp.l   #OPEN, (CAL_OPEN,%a3)       | restart, unless the ECU could not start. Then the best is to go on
    bne     restart_now

7:  lea     VECTORS, %a0                | exceptions are ours too. The ECU's own table is in the flash, which can't be
    lea     (fault,%pc), %a1            | read while it is busy
    lea     (nothing,%pc), %a2
    moveq   #0, %d0
8:  move.l  %a2, %d1                    | 15, 24 to 31 and from 64 on: interrupts. Ignore them
    cmp.w   #15, %d0
    beq.s   10f
    cmp.w   #64, %d0
    bhs.s   10f
    cmp.w   #24, %d0
    blo.s   9f
    cmp.w   #32, %d0
    blo.s   10f
9:  move.l  %a1, %d1                    | anything else is a fault
10: move.l  %d1, (%a0)+
    addq.w  #1, %d0
    cmp.w   #256, %d0
    bne.s   8b
    move.l  #VECTORS, %d0
    movec   %d0, %vbr


| ==== messages ======================================================================================================

| Wait for a message. Its bytes go to MESSAGE, d7 counts them.
listen:
    moveq   #0, %d7
    movea.l %a3, %a2
    tst.b   (MIDWAY,%a3)                | what comes now is the rest of a message that was thrown away. Never take that
    beq.s   next                        | for a whole one: it counts as too long
    sf      (MIDWAY,%a3)
    move.w  #MESSAGE_MAX, %d7
next:
    move.w  #PAUSE_POLLS, %d6
1:  bsr     feed
    move.b  (STATUS,%a6), %d0
    lsr.b   #5, %d0
    bne.s   2f
    subq.w  #1, %d6
    bne.s   1b
    bra.s   listen                      | no message pauses for that long. If one began, its end got lost
2:  move.b  (RECEIVED,%a6), %d1
    cmp.b   #5, %d0
    bhs.s   ended
    cmp.w   #MESSAGE_MAX, %d7           | too long for us. Don't keep any more of it
    bhs.s   next
    move.b  %d1, (%a2)+
    addq.w  #1, %d7
    bra.s   next

ended:
    move.b  %d1, %d0
    and.b   #0xC0, %d0
    bne.s   damaged
    and.b   #0x30, %d1                  | one of our own answers
    bne.s   listen
    cmp.w   #MESSAGE_MAX, %d7
    bhs.s   listen
    bsr.s   handle
    bra.s   listen

damaged:
    addq.w  #1, (DAMAGED,%a3)
    and.b   #3, %d1                     | a break ends high speed for everybody. If that is what we were started with,
    cmp.b   #3, %d1                     | the app looks for us there, so make sure that we stay
    bne.s   listen
    move.w  (SPEED,%a3), %d0
    btst    #FAST, %d0
    beq.s   listen
    move.w  %d0, (%a6)
    bra.s   listen


handle:
    cmp.w   #4, %d7
    blo.s   not_for_us
    move.b  (MESSAGE,%a3), %d0          | 6C or 6D
    and.b   #0xFE, %d0
    cmp.b   #0x6C, %d0
    bne.s   not_for_us
    cmp.b   #0xF0, (SOURCE,%a3)
    bne.s   not_for_us
    move.b  (MODE,%a3), %d0
    cmp.b   #0x10, (TARGET,%a3)
    beq.s   1f
    cmp.b   #0xFE, (TARGET,%a3)         | to everybody. Of those only the restart is for us
    bne.s   not_for_us
    cmp.b   #0x20, %d0
    beq     restart
not_for_us:
    rts

1:  cmp.b   #0x35, %d0
    beq     read
    cmp.b   #0x36, %d0
    beq     program
    cmp.b   #0x3D, %d0
    beq.s   special
    cmp.b   #0x20, %d0
    beq     restart
    moveq   #NO_SUCH_MODE, %d0
    bra     refuse

special:
    cmp.w   #5, %d7
    blo.s   bad_format
    move.b  (TYPE,%a3), %d0
    beq.s   version
    cmp.b   #1, %d0
    beq.s   identify
    cmp.b   #2, %d0
    beq     crc
    cmp.b   #5, %d0
    beq     erase
    cmp.b   #7, %d0
    beq     copy
bad_format:
    moveq   #BAD_FORMAT, %d0
    bra     refuse


| 3D 00: who this is, and how it is doing.
version:
    cmp.w   #5, %d7
    bne.s   bad_format
    bsr     answer_3d
    move.b  #0x53, (%a1)+               | S, for Samson
    move.b  #1, (%a1)+                  | version 1
    move.b  (FAULTS,%a3), (%a1)+
    move.b  (DAMAGED,%a3), (%a1)+
    move.b  (DAMAGED+1,%a3), (%a1)+
    bra     send


| 3D 01: which flash chip this is. Nothing is erased or programmed before this has found the right one.
identify:
    cmp.w   #5, %d7
    bne.s   bad_format
    bsr     flash_on
    move.w  #0xAAAA, 0x0AAA:w
    move.w  #0x5555, 0x0554:w
    move.w  #0x9090, 0x0AAA:w           | "autoselect": it now shows who it is instead of what it holds
    move.w  0x0000:w, %d0
    swap    %d0
    move.w  0x0002:w, %d0
    move.w  #0xF0F0, 0x0000:w           | and back
    bsr     flash_off
    and.l   #0x00FFFFFF, %d0            | the upper half of the maker's word is undefined
    cmp.l   #CHIP, %d0
    seq     (CHIP_OK,%a3)
    bsr     answer_3d
    move.l  %d0, %d1
    rol.l   #8, %d1
    move.b  %d1, (%a1)+
    bsr     put24
    bra     send


| 3D 02: the CRC of a range. 64 KB of it at a time, which takes about 0.15 seconds: a longer range is answered with
| 7D FF, "not yet", until it has been asked for often enough.
crc:
    cmp.w   #11, %d7
    bne.s   bad_format
    lea     (TYPE+1,%a3), %a0
    bsr     get24
    move.l  %d0, %d2                    | size
    beq     out_of_range
    bsr     get24
    move.l  %d0, %d3                    | from
    bsr     readable
    bne     out_of_range

    tst.l   (CRC_LEFT,%a3)              | is that the one we are working on?
    beq.s   1f
    cmp.l   (CRC_SIZE,%a3), %d2
    bne.s   1f
    cmp.l   (CRC_FROM,%a3), %d3
    beq.s   2f
1:  move.l  %d2, (CRC_SIZE,%a3)
    move.l  %d3, (CRC_FROM,%a3)
    move.l  %d2, (CRC_LEFT,%a3)
    move.l  %d3, (CRC_AT,%a3)
    clr.l   (CRC_NOW,%a3)

2:  move.l  (CRC_LEFT,%a3), %d2
    cmp.l   #0x10000, %d2
    bls.s   3f
    move.l  #0x10000, %d2
3:  sub.l   %d2, (CRC_LEFT,%a3)
    movea.l (CRC_AT,%a3), %a0
    move.l  (CRC_NOW,%a3), %d0
    bsr     add_to_crc
    move.l  %d0, (CRC_NOW,%a3)
    move.l  %a0, (CRC_AT,%a3)

    bsr     answer_3d
    tst.l   (CRC_LEFT,%a3)
    beq.s   4f
    move.b  #0xFF, (-1,%a1)             | not yet
    bra     send

4:  cmp.l   #SPARE, (CRC_FROM,%a3)      | the one that has to be asked for before a copy
    bne.s   5f
    cmp.l   #CAL_SIZE, (CRC_SIZE,%a3)
    bne.s   5f
    st      (COPY_SEEN,%a3)
5:  move.l  (CRC_SIZE,%a3), %d0
    bsr     put24
    move.l  (CRC_FROM,%a3), %d0
    bsr     put24
    move.l  (CRC_NOW,%a3), %d0
    rol.l   #8, %d0
    move.b  %d0, (%a1)+
    ror.l   #8, %d0
    bsr     put24
    bra     send


| 3D 05: erase a sector, SPARE or CAL. Takes a second or more.
erase:
    cmp.w   #8, %d7
    bne     bad_format
    lea     (TYPE+1,%a3), %a0
    bsr     get24
    cmp.l   #SPARE, %d0
    beq.s   1f
    cmp.l   #CAL, %d0
    bne     out_of_range
1:  move.l  %d0, %d4
    bsr     ready_to_change
    bne     not_now
    movea.l %d4, %a0
    bsr     erase_sector
    bra     result


| 3D 07: copy the calibration from SPARE to CAL. This is the step that must not be cut short.
copy:
    cmp.w   #14, %d7
    bne     bad_format
    lea     (TYPE+1,%a3), %a0
    bsr     get24
    cmp.l   #CAL, %d0
    bne     out_of_range
    bsr     get24
    cmp.l   #SPARE, %d0
    bne     out_of_range
    bsr     get24
    cmp.l   #CAL_SIZE, %d0
    bne     out_of_range
    bsr     ready_to_change
    bne     not_now
    tst.b   (COPY_SEEN,%a3)
    beq     not_now

    lea     SPARE, %a1                  | is it a calibration at all?
    move.w  #CAL_SIZE/2-1, %d2
    moveq   #0, %d0
1:  tst.b   %d2                         | (every 256 words)
    bne.s   2f
    bsr     busy
2:  cmp.w   #0xFFFF, (%a1)+
    bne.s   3f
    addq.w  #1, %d0
3:  dbra    %d2, 1b
    cmp.w   #BLANK_MAX, %d0
    bhi     not_now

    lea     CAL, %a0
    bsr     erase_sector
    bne.s   result

    lea     SPARE, %a2
    move.w  #CAL_SIZE/2-1, %d2
4:  move.w  (%a2)+, %d0
    cmp.w   (%a0), %d0                  | blank words are right already
    beq.s   5f
    bsr     program_word
    bne.s   result
    bra.s   6f
5:  bsr     busy
6:  addq.l  #2, %a0
    dbra    %d2, 4b

    lea     CAL, %a0                    | all of it once more
    lea     SPARE, %a2
    move.w  #CAL_SIZE/2-1, %d2
7:  tst.b   %d2
    bne.s   8f
    bsr     busy
8:  cmpm.w  (%a2)+, (%a0)+
    bne.s   9f
    dbra    %d2, 7b
    clr.l   (CAL_OPEN,%a3)              | the ECU can start again
    moveq   #0, %d1
    bra.s   result
9:  subq.l  #2, %a0
    moveq   #COPY_DIFFERS, %d1

| Answer 3D 05 or 3D 07: d1 is 0, or what went wrong at a0.
result:
    bsr     answer_3d
    move.b  %d1, (%a1)+
    beq     send
    move.l  %a0, %d0
    bsr     put24
    bra     send


| 35: read up to 1 KB of flash or RAM.
read:
    cmp.w   #DATA, %d7
    bne     bad_format
    tst.b   (TYPE,%a3)
    bne     bad_format
    bsr     size_and_address
    beq     out_of_range
    cmp.w   #1024, %d2
    bhi     out_of_range
    bsr     readable
    bne     out_of_range
    lea     (ANSWER,%a3), %a1
    move.l  #0x6DF01036, (%a1)+
    move.b  #1, (%a1)+
    lea     (TYPE+1,%a3), %a0           | the same size and address as in the question
    moveq   #5-1, %d0
1:  move.b  (%a0)+, (%a1)+
    dbra    %d0, 1b
    movea.l %d3, %a0
    subq.w  #1, %d2
2:  move.b  %d2, %d0                    | (every 32 bytes)
    and.b   #31, %d0
    bne.s   3f
    bsr     busy
3:  move.b  (%a0)+, (%a1)+
    dbra    %d2, 2b
    lea     (ANSWER+4,%a3), %a0         | the sum, from the type on
    bsr     sum_up
    move.b  %d0, (1,%a1)
    lsr.w   #8, %d0
    move.b  %d0, (%a1)
    addq.l  #2, %a1
    bra     send


| 36: program up to 64 bytes. Type 44 only says whether they would be taken, without a look at what is there now.
program:
    cmp.w   #DATA+2, %d7
    blo     bad_format
    tst.b   (TYPE,%a3)
    beq.s   1f
    cmp.b   #0x44, (TYPE,%a3)
    beq.s   1f
    moveq   #WRONG_TYPE, %d0
    bra     refuse
1:  bsr     size_and_address
    beq.s   2f
    cmp.w   #64, %d2
    bhi.s   2f
    btst    #0, %d2
    beq.s   3f
2:  moveq   #NOT_THAT_MANY, %d0
    bra     refuse
3:  move.w  %d2, %d0
    add.w   #DATA+2, %d0
    cmp.w   %d0, %d7
    beq.s   4f
    moveq   #WRONG_COUNT, %d0
    bra     refuse
4:  lea     (TYPE,%a3), %a0
    lea     (DATA,%a3), %a1
    adda.l  %d2, %a1
    bsr     sum_up
    cmp.w   (%a1), %d0
    beq.s   5f
    moveq   #WRONG_SUM, %d0
    bra     refuse
5:  bsr     changeable
    beq.s   6f
    moveq   #NOT_THERE, %d0
    bra     refuse
6:  tst.b   (CHIP_OK,%a3)
    beq.s   not_now
    tst.b   (TYPE,%a3)
    bne.s   11f

    lsr.w   #1, %d2                     | words
    subq.w  #1, %d2
    move.w  %d2, %d4
    movea.l %d3, %a0
    lea     (DATA,%a3), %a2
7:  move.w  (%a0)+, %d0                 | programming only makes zeros. Where a one is wanted in place of a zero, the
    not.w   %d0                         | sector has to be erased first. Find out before anything is changed
    and.w   (%a2)+, %d0
    bne.s   not_now
    dbra    %d2, 7b

    move.w  %d4, %d2
    movea.l %d3, %a0
    lea     (DATA,%a3), %a2
8:  move.w  (%a2)+, %d0
    cmp.w   (%a0), %d0                  | there already, because the answer to the last try got lost
    beq.s   9f
    bsr     program_word
    bne.s   12f
9:  addq.l  #2, %a0
    dbra    %d2, 8b

    movea.l %d3, %a0                    | all of it once more
    lea     (DATA,%a3), %a2
10: cmpm.w  (%a2)+, (%a0)+
    bne.s   12f
    dbra    %d4, 10b

11: bsr     answer
    move.b  #0x76, (%a1)+
    move.b  (TYPE,%a3), (%a1)+
    move.b  #0x73, (%a1)+
    bra     send
12: moveq   #ABORTED, %d0
    bra.s   refuse


| 20: restart the ECU, with its own software. Not if it could not start.
restart:
    cmp.w   #4, %d7
    bne     bad_format
    tst.l   (CAL_OPEN,%a3)
    bne.s   not_now
    bsr     answer
    move.b  #0x60, (%a1)+
    bsr.s   send
restart_now:
    bra.s   restart_now                 | without food the watchdogs restart it


| ---- answers -------------------------------------------------------------------------------------------------------

not_now:
    moveq   #NOT_NOW, %d0
    bra.s   refuse
out_of_range:
    moveq   #OUT_OF_RANGE, %d0

| 7F, the mode, what it was about, and the reason from d0.
refuse:
    bsr     answer
    move.b  #0x7F, (%a1)+
    lea     (MODE,%a3), %a0
    move.b  (%a0)+, %d2
    move.b  %d2, (%a1)+
    moveq   #0, %d1
    cmp.b   #0x3D, %d2                  | which kind of 3D
    bne.s   1f
    moveq   #1, %d1
1:  and.b   #0xFC, %d2                  | 34 to 37: the type, size and address
    cmp.b   #0x34, %d2
    bne.s   2f
    moveq   #6, %d1
2:  move.w  %d7, %d2                    | but not more than there was
    subq.w  #4, %d2
    cmp.w   %d2, %d1
    bls.s   4f
    move.w  %d2, %d1
    bra.s   4f
3:  move.b  (%a0)+, (%a1)+
4:  dbra    %d1, 3b
    move.b  %d0, (%a1)+

| Send the answer. It starts at ANSWER and ends before a1.
send:
    lea     (ANSWER,%a3), %a0
    move.l  %a1, %d2
    sub.l   %a0, %d2
    move.w  #SEND_POLLS, %d3            | the last one has to be on its way
1:  bsr     busy
    move.b  STATUS_BUSY:w, %d1
    and.b   #3, %d1
    beq.s   2f
    subq.w  #1, %d3
    bne.s   1b
    bra.s   7f

2:  moveq   #FIRST, %d0
3:  move.w  #SEND_POLLS, %d3            | room for one more byte
4:  bsr     busy                        | meanwhile we hear ourselves. Take that out, or it fills up
    move.b  STATUS_BUSY:w, %d1
    and.b   #3, %d1
    subq.b  #3, %d1
    bne.s   5f
    subq.w  #1, %d3
    bne.s   4b
    bra.s   7f
5:  move.b  %d0, (COMMAND,%a6)
    move.b  (%a0)+, (SEND,%a6)
    moveq   #MIDDLE, %d0
    subq.w  #1, %d2
    beq.s   6f
    cmp.w   #1, %d2
    bne.s   3b
    moveq   #LAST, %d0
    bra.s   3b

6:  moveq   #NOTHING, %d0
    bra.s   8f
7:  move.b  #GIVE_UP, %d0               | the bus is blocked. The app will ask again
8:  move.b  %d0, (COMMAND,%a6)
    move.b  #0, (SEND,%a6)
    rts


answer:                                 | start an answer. a1 is where it goes on
    lea     (ANSWER,%a3), %a1
    move.b  #0x6C, (%a1)+
    move.b  #0xF0, (%a1)+
    move.b  #0x10, (%a1)+
    rts

answer_3d:
    bsr.s   answer
    move.b  #0x7D, (%a1)+
    move.b  (TYPE,%a3), (%a1)+
    rts

put24:                                  | the lower three bytes of d0
    swap    %d0
    move.b  %d0, (%a1)+
    rol.l   #8, %d0
    move.b  %d0, (%a1)+
    rol.l   #8, %d0
    move.b  %d0, (%a1)+
    rts

get24:                                  | three bytes, to d0. The flags tell whether that is 0
    moveq   #0, %d0
    move.b  (%a0)+, %d0
    lsl.l   #8, %d0
    move.b  (%a0)+, %d0
    lsl.l   #8, %d0
    move.b  (%a0)+, %d0
    tst.l   %d0
    rts

size_and_address:                       | of a 35 or 36, to d2 and d3. The flags tell whether the size is 0
    lea     (TYPE+3,%a3), %a0
    bsr.s   get24
    move.l  %d0, %d3
    moveq   #0, %d2
    move.b  (TYPE+1,%a3), %d2
    lsl.w   #8, %d2
    move.b  (TYPE+2,%a3), %d2
    tst.w   %d2
    rts

sum_up:                                 | the sum of the bytes from a0 to before a1, to d0
    moveq   #0, %d0
    moveq   #0, %d1
1:  move.b  (%a0)+, %d1
    add.w   %d1, %d0
    cmpa.l  %a1, %a0
    bne.s   1b
    rts


| ---- watchdogs -----------------------------------------------------------------------------------------------------

| Both watchdogs restart the ECU if this does not happen all the time. Changes nothing else.
feed:
    move.w  #0x0055, (SWSR,%a5)
    move.w  #0x00AA, (SWSR,%a5)
    bset    #7, (TOGGLE,%a4)
    bclr    #7, (TOGGLE,%a4)
nothing_more:
    rts

| The same while there is something else to do. What comes in meanwhile is thrown away: tester-present messages, and
| our own answer while it is sent. Changes d1.
busy:
    bsr.s   feed
    move.b  STATUS_BUSY:w, %d1
    lsr.b   #5, %d1
    beq.s   nothing_more
    tst.b   (RECEIVED,%a6)              | reading it takes it out
    subq.b  #5, %d1
    scs     (MIDWAY,%a3)                | it was not the end of a message
    rts

| An interrupt that nobody asked for.
nothing:
    rte


| ---- what may be read, and what may be changed ---------------------------------------------------------------------

| Whether d2 bytes from d3 on can be read: "equal" if so. Anything but flash and RAM would stop the processor.
readable:
    move.l  %d3, %d0
    add.l   %d2, %d0
    cmp.l   #FLASH_END, %d0
    bls.s   yes
    cmp.l   #RAM, %d3
    blo.s   no
    cmp.l   #RAM_END, %d0
    bhi.s   no
yes:
    moveq   #0, %d0
    rts
no:
    moveq   #1, %d0
    rts

| Whether d2 bytes from d3 on are whole words in one of the two sectors: "equal" if so.
changeable:
    btst    #0, %d3
    bne.s   no
    move.l  %d3, %d0
    add.l   %d2, %d0
    cmp.l   #CAL, %d3
    blo.s   no
    cmp.l   #CAL+CAL_SIZE, %d0
    bls.s   yes
    cmp.l   #SPARE, %d3
    blo.s   no
    cmp.l   #SPARE+SPARE_SIZE, %d0
    bls.s   yes
    bra.s   no

| Whether this may erase at all: the right chip, and every byte of this program as it was built. "Equal" if so.
ready_to_change:
    tst.b   (CHIP_OK,%a3)
    beq.s   no

| Whether this program is as it was built: "equal" if so.
intact:
    lea     (start,%pc), %a0
    move.l  #seal-start, %d2
    moveq   #0, %d0
    bsr.s   add_to_crc
    cmp.l   (%a0), %d0                  | which is at the seal now
    rts


| ---- CRC -----------------------------------------------------------------------------------------------------------

| Go on with the CRC in d0, over d2 bytes from a0. Polynomial 04C11DB7, highest bit first, nothing turned over, and it
| starts from 0. Leaves a0 behind the last byte.
add_to_crc:
    lea     CRC_TABLE, %a1
1:  bsr     busy                        | every 64 bytes
    moveq   #64, %d3
    cmp.l   %d3, %d2
    bhs.s   2f
    move.l  %d2, %d3
2:  sub.l   %d3, %d2
    subq.w  #1, %d3
3:  rol.l   #8, %d0
    moveq   #0, %d1
    move.b  (%a0)+, %d1
    eor.b   %d0, %d1
    clr.b   %d0
    move.l  (%a1,%d1.w*4), %d1
    eor.l   %d1, %d0
    dbra    %d3, 3b
    tst.l   %d2
    bne.s   1b
    rts


| ==== flash =========================================================================================================
|
| A command is three or more writes to certain addresses, and the chip ignores anything else. It works on the lower
| byte of each. While the chip erases or programs, reading gives its state instead of its content: bit 7 is the opposite
| of what it will be, bit 6 changes with every read, and bit 5 is set if it gives up.

flash_on:
    move.w  #WRITE_ON, (CSOR0,%a5)
    move.w  #READ_ONLY, (CSORBT,%a5)
    rts

flash_off:
    move.w  #WRITE_OFF, (CSOR0,%a5)
    move.w  #READ_ONLY, (CSORBT,%a5)
    rts

| Erase the sector at a0. "Equal" if it is blank now. Otherwise d1 says why not, and a0 where. Changes d0 to d3 and a1.
|
| This is the only place that erases.
erase_sector:
    moveq   #NEVER, %d1
    tst.b   (CHIP_OK,%a3)
    beq     5f
    move.l  #CAL_SIZE/4, %d3
    cmpa.l  #CAL, %a0
    bne.s   1f
    move.l  #OPEN, (CAL_OPEN,%a3)
    bra.s   2f
1:  cmpa.l  #SPARE, %a0
    bne     5f
    sf      (COPY_SEEN,%a3)
    move.l  #SPARE_SIZE/4, %d3
2:  clr.l   (CRC_LEFT,%a3)

    bsr.s   flash_on
    move.w  #0xAAAA, 0x0AAA:w
    move.w  #0x5555, 0x0554:w
    move.w  #0x8080, 0x0AAA:w
    move.w  #0xAAAA, 0x0AAA:w
    move.w  #0x5555, 0x0554:w
    move.w  #0x3030, (%a0)
    bsr.s   flash_off

    move.l  #ERASE_POLLS, %d2
3:  bsr     busy
    move.w  (%a0), %d0
    btst    #7, %d0                     | blank is all ones, so this is 0 until then
    bne.s   6f
    move.w  (%a0), %d1
    eor.w   %d0, %d1
    btst    #6, %d1                     | it stands still, so the chip is not at work. Is the sector protected?
    beq.s   6f
    btst    #5, %d0
    bne.s   4f
    subq.l  #1, %d2
    bne.s   3b
    moveq   #TOO_SLOW, %d1
    bra.s   leave
4:  move.w  (%a0), %d0                  | both may have changed at the same moment
    btst    #7, %d0
    bne.s   6f
    moveq   #GAVE_UP, %d1
    bra.s   leave

6:  movea.l %a0, %a1                    | trust is good
7:  tst.b   %d3                         | (every 256 times 4 bytes)
    bne.s   8f
    bsr     busy
8:  move.l  (%a1)+, %d0
    addq.l  #1, %d0
    bne.s   9f
    subq.l  #1, %d3
    bne.s   7b
    moveq   #0, %d1
    rts
9:  lea     (-4,%a1), %a0
    moveq   #NOT_BLANK, %d1

| Bring the chip back to where it can be read, after it failed. Keeps d1, and leaves "not equal".
leave:
    bsr     flash_on
    move.w  #0xF0F0, 0x0000:w
    bsr     flash_off
5:  tst.b   %d1
    rts


| Program the word d0 at a0. "Equal" if it is there now, otherwise d1 says why not. Changes d1, d5, d6.
|
| This is the only place that programs.
program_word:
    move.l  %a0, %d1
    and.l   #0xFFFF8001, %d1            | an even address in CAL
    cmp.l   #CAL, %d1
    beq.s   1f
    and.l   #0xFFFF0001, %d1            | or in SPARE
    cmp.l   #SPARE, %d1
    bne.s   6f
    sf      (COPY_SEEN,%a3)
1:  tst.b   (CHIP_OK,%a3)
    beq.s   6f
    clr.l   (CRC_LEFT,%a3)

    bsr     flash_on
    move.w  #0xAAAA, 0x0AAA:w
    move.w  #0x5555, 0x0554:w
    move.w  #0xA0A0, 0x0AAA:w
    move.w  %d0, (%a0)
    bsr     flash_off

    move.w  #WORD_POLLS, %d6
2:  bsr     busy
    move.w  (%a0), %d1
    move.w  %d1, %d5
    eor.w   %d0, %d5
    btst    #7, %d5
    beq.s   4f
    btst    #5, %d1
    bne.s   3f
    subq.w  #1, %d6
    bne.s   2b
    moveq   #TOO_SLOW, %d1
    bra.s   leave
3:  move.w  (%a0), %d5                  | both may have changed at the same moment
    eor.w   %d0, %d5
    btst    #7, %d5
    beq.s   4f
    moveq   #GAVE_UP, %d1
    bra     leave

4:  cmp.w   (%a0), %d0                  | all 16 bits, now that it is done
    beq.s   5f
    moveq   #DIFFERS, %d1
    bra     leave
5:  moveq   #0, %d1
    rts
6:  moveq   #NEVER, %d1
    rts


| After a fault the chip may still be at work. Wait until bit 6 stands still, then make sure that it can be read.
settle:
    move.l  #ERASE_POLLS, %d2
1:  bsr     feed
    move.w  0x0000:w, %d0
    move.w  0x0000:w, %d1
    eor.w   %d0, %d1
    btst    #6, %d1
    beq.s   2f
    btst    #5, %d0
    bne.s   2f
    subq.l  #1, %d2
    bne.s   1b
2:  moveq   #0, %d1
    bra     leave


| ==== end ===========================================================================================================

    .balign 4
seal:
    .long   0                           | build.py puts the CRC of everything before it here
