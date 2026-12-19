// Writes what Ghidra's flat interface finds with findStrings and findPascalStrings in the
// current program, for tools/golden/dump_strings.py. The first argument is the file to
// write; each other names a search: "findStrings,<shortest>,<alignment>,<zero needed>,
// <every width>" or "findPascalStrings,<shortest>,<alignment>". The search's line comes
// first, then a line for each string: where it starts in hexadecimal, its length, its type
// and its text, with each character outside printable ASCII, and the backslash, written as
// a backslash, the letter u and four hexadecimal digits. The file is written only when every
// search is done.
//@category Ouroboros

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;

import ghidra.app.script.GhidraScript;
import ghidra.program.util.string.FoundString;

public class DumpStrings extends GhidraScript {

	@Override
	protected void run() throws Exception {
		String[] args = getScriptArgs();
		StringBuilder out = new StringBuilder();
		for (int i = 1; i < args.length; i++) {
			String[] search = args[i].split(",");
			int shortest = Integer.parseInt(search[1]);
			int alignment = Integer.parseInt(search[2]);
			List<FoundString> found = search[0].equals("findStrings")
					? findStrings(null, shortest, alignment, Boolean.parseBoolean(search[3]),
						Boolean.parseBoolean(search[4]))
					: findPascalStrings(null, shortest, alignment, false);
			out.append(args[i]).append('\n');
			for (FoundString string : found) {
				out.append(Long.toHexString(string.getAddress().getOffset()))
						.append(' ')
						.append(string.getLength())
						.append(' ')
						.append(string.getDataType().getName())
						.append(' ')
						.append(escaped(string.getString(currentProgram.getMemory())))
						.append('\n');
			}
		}
		Files.writeString(Path.of(args[0]), out.toString(), StandardCharsets.UTF_8);
	}

	private static String escaped(String text) {
		StringBuilder out = new StringBuilder();
		for (char c : text.toCharArray()) {
			if (c >= 0x20 && c <= 0x7e && c != '\\') {
				out.append(c);
			}
			else {
				out.append(String.format("\\u%04x", (int) c));
			}
		}
		return out.toString();
	}
}
