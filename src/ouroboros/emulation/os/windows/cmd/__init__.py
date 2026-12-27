"""`cmd.exe`, the programs it starts and the scripts they are given, on the made-up machine.

A program that lives off the land has Windows' own tools do its work. Nothing is started: the
command line is read (`command`, by the table in `rules`) and followed (`shell`, with the
grammar in `line`), and what its commands do is done to the model: those `cmd` has of its own
in `builtins`, other programs in `programs`, PowerShell and the script host in `scripts`.
"""
