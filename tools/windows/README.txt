RECVX-PSP data builder for Windows
==================================

Creates the "data" folder that the RECVX-PSP EBOOT.PBP needs, from your own
copy of Resident Evil Code: Veronica X for PlayStation 2 (USA, SLUS-20184).

1. Extract this whole zip to a folder (right-click > Extract All).
2. Run "RECVX Data Builder.exe".
3. Choose your disc image (.iso) and an output folder, then click
   "Build data folder". A "data" folder is created inside the output folder.
   Converting the movies takes a while; you can cancel and continue later,
   finished movies are reused.
4. Copy the "data" folder next to EBOOT.PBP on the memory stick, e.g.
       PSP\GAME\RECVX\EBOOT.PBP
       PSP\GAME\RECVX\data\

Tip: choose PSP\GAME\RECVX on the memory stick as the output folder to write
the data there directly.

The disc image must be a plain .iso dump of the DVD (not BIN/CUE, CHD or CSO).
Nothing needs to be installed: Python and FFmpeg are included.

Command line (optional):
    runtime\python.exe app\data_builder.py --iso recvx.iso --output D:\PSP\GAME\RECVX

Licenses for the included Python and FFmpeg are in the "licenses" folder.
