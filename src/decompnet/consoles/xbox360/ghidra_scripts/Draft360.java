// Decompile the functions listed in a file ("name address" per line) from raw PowerPC code. args: list out
import ghidra.app.script.GhidraScript;
import ghidra.app.decompiler.*;
import ghidra.program.model.address.Address;
import ghidra.program.model.listing.Function;
import java.io.*;
import java.nio.file.*;

public class Draft360 extends GhidraScript {
    public void run() throws Exception {
        String[] args = getScriptArgs();
        DecompInterface decompiler = new DecompInterface();
        decompiler.openProgram(currentProgram);
        int done = 0;
        try (PrintWriter out = new PrintWriter(args[1], "UTF-8")) {
            for (String line : Files.readAllLines(Paths.get(args[0]))) {
                String[] parts = line.trim().split(" ");
                if (parts.length != 2) continue;
                Address at = toAddr(Long.parseLong(parts[1], 16));
                disassemble(at);
                Function f = getFunctionAt(at);
                if (f == null) f = createFunction(at, parts[0]);
                if (f == null) continue;
                DecompileResults r = decompiler.decompileFunction(f, 30, monitor);
                if (r == null || r.getDecompiledFunction() == null) continue;
                out.println("//=== " + parts[0]);
                out.println(r.getDecompiledFunction().getC());
                done++;
            }
        }
        println("decompiled " + done);
    }
}
