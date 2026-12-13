# p2m-scan.awk: our check's refusal scan, for the sandbox (which has bash and awk, no Python).
# It mirrors our check's scan_lines(): aisathome_harness.lean.axioms.scan_lines with the forbidden list, on the
# text with comments blanked (string contents are read), plus any string literal holding a `{`.
# Run it as `LC_ALL=C awk -f p2m-scan.awk FILE` (bytes). Output, one line per reason found, in the
# check's order: <reason><TAB><line>,<line>,... (1-based; a line repeats once per hit).
# Where it cannot be exact it is stricter, never laxer: a keyword next to a non-ASCII letter counts.
# A test compares it with scan_lines() on recorded solution files.

BEGIN {
    NR_REASONS = split("sorry|admit|native_decide|declares an axiom|implemented_by/extern|debug.skipKernelTC|meta-level command|elaborator extension|unsafe|imports a platform theorem (a sketch, not a proof)|imports another solution or check", REASON, "|")
    BRACED = "a string literal with `{` (possible interpolation, whose code the scan cannot be sure to see)"
    WORD = "[A-Za-z0-9_]"          # \w (ASCII; see the header)
    KW = "[A-Za-z0-9_.']"          # axioms._KW: (?<![\w.'])
    depth = 0; instr = 0; inraw = 0; interp = 0; bdepth = 0
}

function ident(c) {     # lexer._ident: letters, digits, _'!?. and (here) any non-ASCII byte
    return c ~ /[A-Za-z0-9_'!?.]/ || (c != "" && c !~ /[ -~\t\r]/)
}

function add(k, line,    v) { v = (k in HITS) ? HITS[k] "," line : line; HITS[k] = v }

# every match of `re` in `s` whose preceding char is not in `pre` ("" = no condition) and, if `wb`,
# whose next char is not a word char; one hit per match (as re.finditer)
function find(s, re, pre, wb, k,    t, off, st, a, b) {
    t = s; off = 0
    while (match(t, re)) {
        st = off + RSTART
        a = (st > 1) ? substr(s, st - 1, 1) : ""
        b = substr(s, st + RLENGTH, 1)
        if ((pre == "" || a == "" || a !~ pre) && (!wb || b == "" || b !~ WORD))
            add(k, FNR)
        off = st; t = substr(s, st + 1)
    }
}

{
    s = $0; n = length(s); m = ""; i = 1; prev = ""
    while (i <= n) {
        c = substr(s, i, 1); two = substr(s, i, 2)
        if (depth > 0) {                                    # nested block comment
            if (two == "/-") { depth++; m = m "  "; i += 2; prev = "-"; continue }
            if (two == "-/") { depth--; m = m "  "; i += 2; prev = "/"; continue }
            m = m " "; i++; prev = c; continue
        }
        if (inraw) {                                        # raw string r#"..."#
            if (substr(s, i, length(rawend)) == rawend) { m = m rawend; i += length(rawend); inraw = 0; prev = "\""; continue }
            m = m c; i++; prev = c; continue
        }
        if (instr) {                                        # string literal: kept, read by the scan
            if (c == "\\") { m = m two; i += 2; prev = "x"; continue }
            if (c == "{") { sbrace = 1; if (interp) bdepth++ }
            if (c == "}" && interp && bdepth > 0) bdepth--
            m = m c; i++; prev = c
            if (c == "\"" && bdepth == 0) { instr = 0; if (sbrace) BR = (BR == "") ? sline : BR "," sline }
            continue
        }
        if (two == "--") { while (i <= n) { m = m " "; i++ }; break }
        if (two == "/-") { depth = 1; m = m "  "; i += 2; prev = "-"; continue }
        if (c == "\"") {
            instr = 1; sbrace = 0; bdepth = 0; sline = FNR
            interp = (m ~ /(^|[^A-Za-z0-9_.'])[smf]![ \t]*$/)
            m = m c; i++; prev = c; continue
        }
        if (substr(s, i, 2) == "\302\253") {               # «name»: code, may hold anything
            j = index(substr(s, i + 2), "\302\273")
            k = (j == 0) ? n + 1 : i + 2 + j + 1
            m = m substr(s, i, k - i); i = k; prev = "x"; continue
        }
        if (c == "r" && !ident(prev) && match(substr(s, i), /^r#*"/)) {
            hashes = substr(s, i + 1, RLENGTH - 2); rawend = "\"" hashes
            m = m substr(s, i, RLENGTH); i += RLENGTH; inraw = 1; prev = "\""; continue
        }
        if (c == "'" && !ident(prev)) {
            t = substr(s, i)
            if (match(t, /^'(\\(x[0-9a-fA-F][0-9a-fA-F]|u[{][0-9a-fA-F]+[}]|u[0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F]|.)|[^\\'])'/) || \
                match(t, /^'[^ -~\t][^ -~\t]*'/)) {
                m = m substr(t, 1, RLENGTH); i += RLENGTH; prev = "'"; continue
            }
        }
        m = m c; i++; prev = c
    }
    # the patterns, on the line with comments blanked (the forbidden list, in its order)
    find(m, "sorry", WORD, 1, 1)
    find(m, "admit", WORD, 1, 2)
    find(m, "native_decide", WORD, 1, 3)
    find(m, "axiom", KW, 1, 4)
    find(m, "implemented_by", WORD, 1, 5)
    find(m, "@\\[[ \t]*extern", "", 1, 5)
    find(m, "skipKernelTC", WORD, 1, 6)
    find(m, "run_cmd|run_elab|run_meta|run_tac|#eval|#exit", KW, 1, 7)
    find(m, "elab|elab_rules|macro|macro_rules|initialize|builtin_initialize", KW, 1, 8)
    find(m, "unsafe", WORD, 1, 9)
    find(m, "import[ \t]+Theorems\\.", KW, 0, 10)
    find(m, "import[ \t]+(Solutions|Checks)\\.", KW, 0, 11)
}

END {
    if (instr && sbrace) BR = (BR == "") ? sline : BR "," sline     # an unterminated string runs to the end
    for (k = 1; k <= NR_REASONS; k++) if (k in HITS) printf "%s\t%s\n", REASON[k], HITS[k]
    if (BR != "") printf "%s\t%s\n", BRACED, BR
}
