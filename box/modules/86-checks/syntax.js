const ts = require("/opt/node-packages/node_modules/typescript");
const fs = require("node:fs");

const kinds = {".ts": ts.ScriptKind.TS, ".mts": ts.ScriptKind.TS, ".cts": ts.ScriptKind.TS, ".tsx": ts.ScriptKind.TSX,
  ".jsx": ts.ScriptKind.JSX};

function syntaxError(path) {
  const kind = kinds[path.slice(path.lastIndexOf(".")).toLowerCase()] ?? ts.ScriptKind.JS;
  try {
    const source = ts.createSourceFile(path, fs.readFileSync(path, "utf8"), ts.ScriptTarget.Latest, false, kind);
    return source.parseDiagnostics.slice(0, 3).map((diagnostic) => {
      const {line, character} = source.getLineAndCharacterOfPosition(diagnostic.start);
      return `line ${line + 1}, column ${character + 1}: ${ts.flattenDiagnosticMessageText(diagnostic.messageText, " ")}`;
    }).join("; ");
  } catch {
    // A vanished file or a parser stack overflow must not discard the other files' diagnostics.
    return;
  }
}

console.log(JSON.stringify(Object.fromEntries(process.argv.slice(2).map((path) => [path, syntaxError(path)]))));
