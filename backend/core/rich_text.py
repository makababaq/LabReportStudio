import re
from dataclasses import dataclass
from typing import Iterator


SUBHEADING = re.compile(r"^[ \t]*###[ \t]+([^\r\n]+)$", re.MULTILINE)
_MATH = re.compile(
    r"(?<!\\)(?P<display>\$\$(?P<display_tex>.+?)\$\$|\\\[(?P<bracket_tex>.+?)\\\])"
    r"|(?<![\\$])\$(?!\$)(?P<inline_tex>(?:\\[^\r\n]|[^\\$\r\n])+?)\$"
    r"|(?<!\\)\\\((?P<parenthesis_tex>.+?)\\\)",
    re.DOTALL,
)

_MATH_COMMANDS = frozenset(
    r"""
    alpha beta gamma delta epsilon varepsilon zeta eta theta vartheta iota kappa
    varkappa lambda mu nu xi omicron pi varpi rho varrho sigma varsigma tau upsilon
    phi varphi chi psi omega Gamma Delta Theta Lambda Xi Pi Sigma Upsilon Phi Psi Omega
    pm mp times div cdot cdots ldots vdots ddots dots ast star circ bullet oplus ominus
    otimes oslash odot cap cup setminus wedge vee neg land lor perp parallel mid nmid
    le leq ge geq ne neq sim simeq approx equiv propto cong ll gg prec succ subset
    supset subseteq supseteq not in notin ni emptyset varnothing forall exists nexists
    to mapsto gets leftarrow rightarrow leftrightarrow longleftarrow longrightarrow
    longleftrightarrow Leftarrow Rightarrow Leftrightarrow Longleftarrow Longrightarrow
    Longleftrightarrow upuparrows uparrow downarrow hookrightarrow
    infty partial nabla sum prod coprod int iint iiint oint limits nolimits
    sin cos tan cot sec csc arcsin arccos arctan sinh cosh tanh coth log ln lg
    exp lim liminf limsup min max arg det dim gcd inf sup mod bmod pmod
    frac dfrac tfrac sqrt binom dbinom tbinom
    left right middle big Big bigg Bigg bigl bigr Bigl Bigr biggl biggr Biggl Biggr
    langle rangle lvert rvert lVert rVert vert Vert lfloor rfloor lceil rceil backslash
    mathrm mathbf mathit mathsf mathtt mathcal mathbb mathfrak boldsymbol bm operatorname
    text textrm textit textbf textnormal mathnormal displaystyle textstyle scriptstyle
    scriptscriptstyle
    bar overline underline hat widehat tilde widetilde vec dot ddot breve check acute
    grave mathring overbrace underbrace overset underset
    overrightarrow overleftarrow overleftrightarrow phantom hphantom vphantom
    quad qquad enspace thinspace medspace thickspace negthinspace space
    degree angstrom ohm Omega hbar ell wp Re Im aleph top bot prime
    color
    """.split()
)
_MATH_SYMBOLS = frozenset(" ,;:!%#&$_{}|/\\")
_MATH_ENVIRONMENTS = frozenset({"aligned", "gathered", "split", "matrix", "pmatrix", "bmatrix", "Bmatrix", "vmatrix", "Vmatrix", "smallmatrix", "cases"})
_MATH_TOKEN = re.compile(r"\\(?P<command>[A-Za-z]+|[^\r\n])|(?P<literal>.)", re.DOTALL)
_ENVIRONMENT = re.compile(r"[ \t]*\{([A-Za-z]+)\}")


@dataclass(frozen=True)
class Math:
    source: str
    formula: str
    display: bool


def math_parts(text: str) -> Iterator[str | Math]:
    end = 0
    for match in _MATH.finditer(text):
        yield text[end:match.start()]
        formula = next(value for key, value in match.groupdict().items() if key.endswith("_tex") and value is not None)
        yield Math(match[0], formula.strip(), match["display"] is not None)
        end = match.end()
    yield text[end:]


def safe_formula(formula: str) -> bool:
    """Limit draft formulas to math notation before putting them into a compilable source file."""
    if not formula or len(formula) > 6000 or "^^" in formula:
        return False
    depth = 0
    environments = []
    offset = 0
    while offset < len(formula):
        match = _MATH_TOKEN.match(formula, offset)
        offset = match.end()
        command, literal = match.groups()
        if command in {"begin", "end"}:
            environment = _ENVIRONMENT.match(formula, offset)
            if environment is None or environment[1] not in _MATH_ENVIRONMENTS:
                return False
            offset = environment.end()
            if command == "begin":
                environments.append((environment[1], depth))
            elif not environments or environments.pop() != (environment[1], depth):
                return False
        elif command is not None and command not in _MATH_COMMANDS and command not in _MATH_SYMBOLS:
            return False
        elif literal == "{":
            depth += 1
            if depth > 64:
                return False
        elif literal == "}":
            depth -= 1
            if depth < 0:
                return False
        elif literal is not None and (
            literal in r"\%#$"
            or (ord(literal) < 32 and literal not in "\n\r\t")
            or (literal == "&" and not environments)
        ):
            return False
    return depth == 0 and not environments
