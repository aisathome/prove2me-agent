# p2m-imports.awk: the modules a Lean file's header imports, one per line, for knowledge-v17's p2m-check.
# The header is everything before the first command: blank lines, comments (`--` to the end of the line, nested
# `/- ... -/` blocks, doc comments), `module`, `prelude` and the import lines (`import X`, `public import X`,
# `private import X`, `meta import X`, `import all X`; one module after each `import`). Reading stops at the
# first other token: Lean takes no import after it. Run it as `LC_ALL=C awk -f p2m-imports.awk FILE`.

BEGIN { depth = 0; done = 0 }

done { exit }

{
    s = $0; n = length(s); i = 1; line = ""
    while (i <= n) {
        two = substr(s, i, 2)
        if (depth > 0) {
            if (two == "/-") { depth++; i += 2; continue }
            if (two == "-/") { depth--; i += 2; line = line " "; continue }
            i++; continue
        }
        if (two == "--") break
        if (two == "/-") { depth = 1; i += 2; continue }
        line = line substr(s, i, 1); i++
    }
    k = split(line, w, /[ \t\r]+/)
    j = 1
    while (j <= k) {
        t = w[j]
        if (t == "") { j++; continue }
        if (t == "module" || t == "prelude" || t == "public" || t == "private" || t == "meta" || t == "all") { j++; continue }
        if (t == "import") { inimp = 1; j++; continue }
        if (inimp) { gsub(/[«»]/, "", t); print t; inimp = 0; j++; continue }    # `Lean.«Elab»` too
        done = 1; exit
    }
}
