"""Make a single, absolute command for Orca's Agent Command field. No pip dependencies."""
from pathlib import Path
import argparse
import os
import subprocess
import sys
import tempfile

# Quote arbitrary arguments for CreateProcess (not cmd.exe). Do not invoke the shell.
SOURCE = r'''using System;
using System.Diagnostics;
using System.IO;
using System.Text;
class FreehandOrca {
    static string Quote(string value) {
        var q = new StringBuilder("\""); int n = 0;
        foreach (char c in value) {
            if (c == '\\') { n++; continue; }
            q.Append('\\', c == '\"' ? n*2+1 : n); n=0; q.Append(c);
        }
        return q.Append('\\', n*2).Append('\"').ToString();
    }
    static int Main(string[] argv) {
        string script = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "freehand_pi.py");
        string args = "-I -B " + Quote(script) + " " + string.Join(" ", Array.ConvertAll(argv, Quote));
        var info = new ProcessStartInfo(@"$PYTHON", args);
        info.UseShellExecute = false;
        using (var p = Process.Start(info)) { p.WaitForExit(); return p.ExitCode; }
    }
}'''


def build(out):
    compiler = Path(os.environ['SystemRoot']) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
    script = Path(__file__).with_name('freehand_pi.py').resolve()
    out.mkdir(exist_ok=True, parents=True)
    exe = out / 'FreehandOrca.exe'
    if exe.exists() or (out / script.name).exists():
        sys.exit('Output exists; choose a new empty directory. No files overwritten.')
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / 'FreehandOrca.cs'
        src.write_text(SOURCE.replace('$PYTHON', sys.executable), encoding='utf-8-sig')
        subprocess.run([str(compiler), '/nologo', '/target:exe', '/out:'+str(exe), str(src)], check=True)
        (out / script.name).write_bytes(script.read_bytes())
    subprocess.run([str(exe), '--version'], check=True)
    print(exe)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('dir', nargs='?', default='dist')
    build(Path(p.parse_args().dir).resolve())
