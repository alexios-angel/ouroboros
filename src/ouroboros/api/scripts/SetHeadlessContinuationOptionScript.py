"""Says what becomes of the program once this script ends: ABORT, ABORT_AND_DELETE,
CONTINUE_THEN_DELETE or CONTINUE, given as the script's argument or as the line
`Option continuation = <option>` of SetHeadlessContinuationOptionScript.properties.

    ouro headless <location> <name> -import <file> \\
        -preScript SetHeadlessContinuationOptionScript.py ABORT_AND_DELETE
"""

from ouroboros.api.script import HeadlessContinuationOption, running

script = running()
names = [option.name for option in HeadlessContinuationOption]
script.setHeadlessContinuationOption(
    HeadlessContinuationOption[script.askChoice("Option", "continuation", names)]
)
