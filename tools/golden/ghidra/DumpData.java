// Writes what Ghidra's flat interface does with data in the current program, for
// tools/golden/dump_data.py. The first argument is the file to write; each other is a step,
// run in order: its name, then its arguments, each after a comma, addresses in hexadecimal.
// The steps are "data,<address>,<type>", "dwords,<address>,<count>",
// "ascii,<address>[,<length>]", "unicode,<address>", "at", "containing", "after", "before",
// "undefinedAt", "undefinedAfter" and "undefinedBefore" with an address, "first", "last",
// "clear,<start>,<end>", "remove,<address>" and "disassemble,<address>". A string's
// length of 0 is given to createAsciiString as it is.
//
// The equate steps name the instruction at an address and one of its operands, or the data at
// an address (defined, or else the byte nothing defines): "equate,<address>,<operand>,<name>",
// "dataEquate,<address>,<name>", "getEquate,<address>,<operand>,<value>",
// "getDataEquate,<address>", "equates,<address>,<operand>",
// "removeEquate,<address>,<operand>,<value>", "removeDataEquate,<address>",
// "removeEquates,<address>,<operand>", "removeInstruction,<address>", and "equateTable", which
// lists every equate of the program. A value is in hexadecimal, and the name "-" stands for
// three blanks. An equate is written as its name, its value in hexadecimal, how many references
// it has, and each reference as an address, a colon and an operand; a list of them is joined
// by " | ", and "none" when empty.
//
// The memory-block steps are "block,<start>,<name>,<bytes>", "stream,<start>,<name>,<bytes>,
// <length>" (the bytes given as a stream of that length) and "uninitialized,<start>,<name>,
// <length>", which make a block; "blockAt,<address>", "blocks" and "removeBlock,<address>",
// which removes the block that holds the address; "byte,<address>" and
// "setByte,<address>,<value>"; and "imageBase". Bytes and numbers are in hexadecimal; a
// block's name "-" stands for three blanks, as an equate's does. A block is written as its
// name, its first and last address, whether it is initialized, and its permissions ("rwx",
// a dash for each it lacks); a list of them is joined by " | ". So that what a removal takes
// away can be seen, "label,<address>,<name>", "comment,<address>,<text>",
// "bookmark,<address>,<note>", "reference,<from>,<to>" and "function,<address>,<name>" make
// things, "removeFunction,<address>" removes one, "entry,<address>" adds an entry point and
// "isEntry,<address>" says whether there is one, and "what,<address>" writes what is there: its labels, its end-of-line comment, how
// many bookmarks it has, where its references go and come from, the function that holds it
// and whether an instruction starts there.
//
// Each step's line is the step, a colon, and what it gave back: "null"; "done"; "true" or
// "false"; "error", the exception's class and its message; or data, as where it starts, its
// length, its type, whether it is defined, and its value. A value is "null", "scalar" with
// its bits, whether it is signed and the number, "float" with the bits of the number as a
// Java double, "char" with the character's number, or "text" with the text, each character
// outside printable ASCII, and the backslash, written as a backslash, the letter u and four
// hexadecimal digits. The file is written only when every step is done.
//@category Ouroboros

import java.io.ByteArrayInputStream;
import java.math.BigDecimal;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HexFormat;
import java.util.Iterator;
import java.util.List;

import ghidra.app.script.GhidraScript;
import ghidra.pcode.floatformat.BigFloat;
import ghidra.program.model.address.Address;
import ghidra.program.model.data.ByteDataType;
import ghidra.program.model.data.CharDataType;
import ghidra.program.model.data.DWordDataType;
import ghidra.program.model.data.DataType;
import ghidra.program.model.data.DoubleDataType;
import ghidra.program.model.data.FloatDataType;
import ghidra.program.model.data.QWordDataType;
import ghidra.program.model.data.StringDataType;
import ghidra.program.model.data.TerminatedStringDataType;
import ghidra.program.model.data.TerminatedUnicodeDataType;
import ghidra.program.model.data.UnicodeDataType;
import ghidra.program.model.data.WordDataType;
import ghidra.program.model.listing.Data;
import ghidra.program.model.listing.Function;
import ghidra.program.model.mem.MemoryBlock;
import ghidra.program.model.symbol.Equate;
import ghidra.program.model.symbol.EquateReference;
import ghidra.program.model.symbol.RefType;
import ghidra.program.model.symbol.Reference;
import ghidra.program.model.symbol.SourceType;
import ghidra.program.model.symbol.Symbol;
import ghidra.program.model.symbol.SymbolType;
import ghidra.program.model.scalar.Scalar;

public class DumpData extends GhidraScript {

	@Override
	protected void run() throws Exception {
		String[] args = getScriptArgs();
		StringBuilder out = new StringBuilder();
		for (int i = 1; i < args.length; i++) {
			out.append(args[i]).append(": ");
			try {
				out.append(take(args[i].split(",")));
			}
			catch (Exception e) {
				out.append("error ")
						.append(e.getClass().getSimpleName())
						.append(' ')
						.append(e.getMessage());
			}
			out.append('\n');
		}
		Files.writeString(Path.of(args[0]), out.toString(), StandardCharsets.UTF_8);
	}

	private String take(String[] step) throws Exception {
		Address at = step.length > 1 ? toAddr(Long.parseUnsignedLong(step[1], 16)) : null;
		switch (step[0]) {
			case "data":
				return line(createData(at, type(step[2])));
			case "dwords":
				createDwords(at, Integer.parseInt(step[2]));
				return "done";
			case "ascii":
				return line(step.length > 2 ? createAsciiString(at, Integer.parseInt(step[2]))
						: createAsciiString(at));
			case "unicode":
				return line(createUnicodeString(at));
			case "at":
				return line(getDataAt(at));
			case "containing":
				return line(getDataContaining(at));
			case "after":
				return line(getDataAfter(at));
			case "before":
				return line(getDataBefore(at));
			case "undefinedAt":
				return line(getUndefinedDataAt(at));
			case "undefinedAfter":
				return line(getUndefinedDataAfter(at));
			case "undefinedBefore":
				return line(getUndefinedDataBefore(at));
			case "first":
				return line(getFirstData());
			case "last":
				return line(getLastData());
			case "clear":
				clearListing(at, toAddr(Long.parseLong(step[2], 16)));
				return "done";
			case "remove":
				removeDataAt(at);
				return "done";
			case "disassemble":
				return String.valueOf(disassemble(at));
			case "equate":
				return line(createEquate(getInstructionAt(at), Integer.parseInt(step[2]),
					name(step[3])));
			case "dataEquate":
				return line(createEquate(datum(at), name(step[2])));
			case "getEquate":
				return line(getEquate(getInstructionAt(at), Integer.parseInt(step[2]),
					Long.parseUnsignedLong(step[3], 16)));
			case "getDataEquate":
				return line(getEquate(datum(at)));
			case "equates":
				return lines(getEquates(getInstructionAt(at), Integer.parseInt(step[2])));
			case "removeEquate":
				removeEquate(getInstructionAt(at), Integer.parseInt(step[2]),
					Long.parseUnsignedLong(step[3], 16));
				return "done";
			case "removeDataEquate":
				removeEquate(datum(at));
				return "done";
			case "removeEquates":
				removeEquates(getInstructionAt(at), Integer.parseInt(step[2]));
				return "done";
			case "removeInstruction":
				removeInstructionAt(at);
				return "done";
			case "equateTable": {
				List<Equate> all = new ArrayList<>();
				Iterator<Equate> equates = currentProgram.getEquateTable().getEquates();
				equates.forEachRemaining(all::add);
				return lines(all);
			}
			case "block":
				return line(createMemoryBlock(name(step[2]), at, bytes(step, 3), false));
			case "stream":
				return line(createMemoryBlock(name(step[2]), at,
					new ByteArrayInputStream(bytes(step, 3)), Long.parseLong(step[4], 16), false));
			case "uninitialized":
				return line(
					createMemoryBlock(name(step[2]), at, null, Long.parseLong(step[3], 16), false));
			case "blockAt":
				return line(getMemoryBlock(at));
			case "blocks": {
				List<String> each = new ArrayList<>();
				for (MemoryBlock block : getMemoryBlocks()) {
					each.add(line(block));
				}
				return each.isEmpty() ? "none" : String.join(" | ", each);
			}
			case "removeBlock":
				removeMemoryBlock(getMemoryBlock(at));
				return "done";
			case "byte":
				return Integer.toHexString(getByte(at) & 0xff);
			case "setByte":
				setByte(at, (byte) Integer.parseInt(step[2], 16));
				return "done";
			case "label":
				return createLabel(at, step[2], false).getName();
			case "comment":
				return String.valueOf(setEOLComment(at, step[2]));
			case "bookmark":
				createBookmark(at, "golden", step[2]);
				return "done";
			case "reference":
				currentProgram.getReferenceManager()
						.addMemoryReference(at, toAddr(Long.parseLong(step[2], 16)), RefType.DATA,
							SourceType.USER_DEFINED, 0);
				return "done";
			case "function": {
				Function function = createFunction(at, step[2]);
				return function == null ? "null" : function.getName();
			}
			case "removeFunction":
				removeFunctionAt(at);
				return "done";
			case "entry":
				addEntryPoint(at);
				return "done";
			case "isEntry":
				return String.valueOf(currentProgram.getSymbolTable().isExternalEntryPoint(at));
			case "imageBase":
				return Long.toHexString(currentProgram.getImageBase().getOffset());
			case "what":
				return what(at);
			default:
				throw new IllegalArgumentException("no step " + step[0]);
		}
	}

	private static DataType type(String name) {
		switch (name) {
			case "byte":
				return new ByteDataType();
			case "word":
				return new WordDataType();
			case "dword":
				return new DWordDataType();
			case "qword":
				return new QWordDataType();
			case "float":
				return new FloatDataType();
			case "double":
				return new DoubleDataType();
			case "char":
				return new CharDataType();
			case "string":
				return new StringDataType();
			case "TerminatedCString":
				return new TerminatedStringDataType();
			case "unicode":
				return new UnicodeDataType();
			case "TerminatedUnicode":
				return new TerminatedUnicodeDataType();
			default:
				throw new IllegalArgumentException("no type " + name);
		}
	}

	private static byte[] bytes(String[] step, int index) {
		return HexFormat.of().parseHex(index < step.length ? step[index] : "");
	}

	private static String line(MemoryBlock block) {
		if (block == null) {
			return "null";
		}
		return block.getName() + " " + Long.toHexString(block.getStart().getOffset()) + " " +
			Long.toHexString(block.getEnd().getOffset()) + " " + block.isInitialized() + " " +
			(block.isRead() ? "r" : "-") + (block.isWrite() ? "w" : "-") +
			(block.isExecute() ? "x" : "-");
	}

	private String what(Address at) {
		List<String> labels = new ArrayList<>();
		for (Symbol symbol : currentProgram.getSymbolTable().getSymbols(at)) {
			if (!symbol.isDynamic() && symbol.getSymbolType() == SymbolType.LABEL) {
				labels.add(symbol.getName());
			}
		}
		Collections.sort(labels);
		List<String> from = new ArrayList<>();
		for (Reference reference : getReferencesFrom(at)) {
			from.add(Long.toHexString(reference.getToAddress().getOffset()));
		}
		List<String> to = new ArrayList<>();
		for (Reference reference : getReferencesTo(at)) {
			to.add(Long.toHexString(reference.getFromAddress().getOffset()));
		}
		Collections.sort(from);
		Collections.sort(to);
		Function function = getFunctionContaining(at);
		return "labels " + listed(labels) + "; comment " + getEOLComment(at) + "; bookmarks " +
			getBookmarks(at).length + "; from " + listed(from) + "; to " + listed(to) +
			"; function " + (function == null ? "null" : function.getName()) + "; code " +
			(getInstructionAt(at) != null);
	}

	private static String listed(List<String> names) {
		return names.isEmpty() ? "none" : String.join(" ", names);
	}

	private Data datum(Address at) {
		Data data = getDataAt(at);
		return data != null ? data : getUndefinedDataAt(at);
	}

	private static String name(String given) {
		return given.equals("-") ? "   " : given;
	}

	private static String line(Equate equate) {
		if (equate == null) {
			return "null";
		}
		StringBuilder out = new StringBuilder(equate.getName()).append(' ')
				.append(Long.toHexString(equate.getValue()))
				.append(' ')
				.append(equate.getReferenceCount());
		for (EquateReference reference : equate.getReferences()) {
			out.append(' ')
					.append(Long.toHexString(reference.getAddress().getOffset()))
					.append(':')
					.append(reference.getOpIndex());
		}
		return out.toString();
	}

	private static String lines(List<Equate> equates) {
		if (equates.isEmpty()) {
			return "none";
		}
		List<String> each = new ArrayList<>();
		for (Equate equate : equates) {
			each.add(line(equate));
		}
		return String.join(" | ", each);
	}

	private static String line(Data data) {
		if (data == null) {
			return "null";
		}
		return Long.toHexString(data.getAddress().getOffset()) + " " + data.getLength() + " " +
			data.getDataType().getName() + " " + data.isDefined() + " " + value(data.getValue());
	}

	private static String value(Object value) {
		if (value == null) {
			return "null";
		}
		if (value instanceof Scalar scalar) {
			return "scalar " + scalar.bitLength() + " " + scalar.isSigned() + " " +
				scalar.getBigInteger();
		}
		if (value instanceof BigFloat number) {
			// Every float and double this reads is a double exactly.
			BigDecimal exact = number.toBigDecimal();
			return exact == null ? "float nan"
					: "float " + Long.toHexString(Double.doubleToRawLongBits(exact.doubleValue()));
		}
		if (value instanceof Character character) {
			return "char " + (int) character.charValue();
		}
		if (value instanceof String text) {
			return "text " + escaped(text);
		}
		return value.getClass().getSimpleName() + " " + value;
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
