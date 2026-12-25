| The loader for the flash program: copies it down to where it runs, and starts it.
|
| The ECU's own software takes the program in pieces and puts them in RAM. Meanwhile it needs its stack, at about
| 0xFF80D8, which is where the program has to run. So the pieces go to 0xFF9000, with this loader behind them at
| 0xFFB500. A Mode 36 message of type 80 calls the loader. It never returns: from then on the ECU's own software
| is gone, until the next restart.
|
| Build, with GNU binutils for the 68000 family. It has no absolute references, so it needs no linker:
|
|     m68k-elf-as -mcpu=68332 stage1.s -o stage1.o
|     m68k-elf-objcopy -O binary -j .stage1 stage1.o stage1.bin
|
| For a flash program of another length, change KSIZE here and in ../topdon_x3/tech2_flash_kernel.py, and both
| checksums in PROVEN in ../pcm_tuner/live.py. The loader has to stay behind the program, and below 0xFFB7FF.

    .equ    KSRC,  0x00FF9000      | where the program was put
    .equ    KDST,  0x00FF8000      | where it runs
    .equ    KSIZE, 9324            | its length
    .equ    STACK, 0x00FFA800      | its stack grows down from here, towards the end of the code at 0xFFA46C

    .section .stage1,"ax"
    .global Stage1Start
Stage1Start:
    ori.w   #0x0700, %sr           | no more interrupts
    move.l  #STACK, %sp            | the old stack is where the program goes
    move.l  #KSRC, %a0
    move.l  #KDST, %a1
    move.l  #KSIZE, %d0
1:  move.b  (%a0)+, (%a1)+
    subq.l  #1, %d0
    bne.s   1b
    move.l  #KDST, %a0
    jmp     (%a0)
