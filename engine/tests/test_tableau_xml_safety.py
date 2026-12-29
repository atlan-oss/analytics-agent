"""XML attacks: a Tableau file is parsed with `xml.etree`, so a hostile one is refused before it is.

`xml.etree` expands internal entities (billion laughs) and is where external-entity tricks
start. Tableau never writes a DOCTYPE, so the parser refuses any document that declares one —
loose or packaged, whatever its encoding — before the tree parser sees it, and a normal
workbook parses to exactly the tree it always did.
"""
from __future__ import annotations

import plain_pytest as pytest

import xml.etree.ElementTree as ET
import zipfile


from metrics_agent.plugs.readers import tableau

DECL = "<?xml version='1.0' encoding='utf-8' ?>\n"

LAUGHS = DECL + """<!DOCTYPE workbook [
  <!ENTITY lol "lol">
  <!ENTITY lol1 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">
  <!ENTITY lol2 "&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;">
  <!ENTITY lol3 "&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;">
  <!ENTITY lol4 "&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;">
  <!ENTITY lol5 "&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;">
  <!ENTITY lol6 "&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;">
  <!ENTITY lol7 "&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;">
  <!ENTITY lol8 "&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;">
  <!ENTITY lol9 "&lol8;&lol8;&lol8;&lol8;&lol8;&lol8;&lol8;&lol8;&lol8;&lol8;">
]>
<workbook><datasources><datasource name='&lol9;'/></datasources></workbook>
"""

EXTERNAL_ENTITY = DECL + """<!DOCTYPE datasource [
  <!ENTITY secret SYSTEM "file:///etc/hostname">
]>
<datasource formatted-name='&secret;'/>
"""

EXTERNAL_DTD = DECL + """<!DOCTYPE workbook SYSTEM "http://dtd.example/tableau.dtd">
<workbook/>
"""


def _write(tmp_path, name: str, text: str, encoding: str = "utf-8"):
    p = tmp_path / name
    p.write_bytes(text.encode(encoding))
    return p


def test_an_entity_expansion_bomb_in_a_loose_workbook_is_refused(tmp_path):
    with pytest.raises(tableau.UnsafeXMLError, match="DOCTYPE"):
        tableau._read_xml(_write(tmp_path, "bomb.twb", LAUGHS))


def test_an_entity_expansion_bomb_inside_a_package_is_refused(tmp_path):
    pkg = tmp_path / "bomb.twbx"
    with zipfile.ZipFile(pkg, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Data/bomb.twb", LAUGHS)
    with pytest.raises(tableau.UnsafeXMLError, match=r"bomb\.twbx: 'Data/bomb\.twb'"):
        tableau._read_xml(pkg)


def test_an_external_entity_is_refused_and_never_resolved(tmp_path):
    with pytest.raises(tableau.UnsafeXMLError):
        tableau._read_xml(_write(tmp_path, "x.tds", EXTERNAL_ENTITY))


def test_an_external_dtd_is_refused(tmp_path):
    with pytest.raises(tableau.UnsafeXMLError):
        tableau._read_xml(_write(tmp_path, "x.twb", EXTERNAL_DTD))


def test_a_doctype_behind_a_utf16_declaration_is_still_seen(tmp_path):
    """A byte search for `<!DOCTYPE` would miss this; expat's tokeniser does not."""
    text = LAUGHS.replace("encoding='utf-8'", "encoding='UTF-16'")
    p = _write(tmp_path, "wide.twb", text, "utf-16")
    assert b"<!DOCTYPE" not in p.read_bytes()
    with pytest.raises(tableau.UnsafeXMLError):
        tableau._read_xml(p)


def test_the_declaration_handlers_refuse_on_their_own(monkeypatch):
    """Each handler raises by itself, so none depends on the DOCTYPE one firing first."""
    made = []
    real = tableau.expat.ParserCreate
    monkeypatch.setattr(tableau.expat, "ParserCreate",
                        lambda *a, **k: made.append(real(*a, **k)) or made[-1])
    tableau._refuse_declarations("w.twb", b"<workbook/>")
    p, = made
    for attr, what in (("StartDoctypeDeclHandler", "a DOCTYPE"),
                       ("EntityDeclHandler", "an ENTITY"),
                       ("ExternalEntityRefHandler", "an external entity reference")):
        with pytest.raises(tableau.UnsafeXMLError, match=what):
            getattr(p, attr)()


def test_malformed_xml_is_still_reported_by_the_tree_parser(tmp_path):
    with pytest.raises(ET.ParseError):
        tableau._read_xml(_write(tmp_path, "broken.twb", "<workbook><datasources></workbook>"))


def test_a_loose_file_over_the_cap_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(tableau, "MAX_XML_MEMBER_BYTES", 1024)
    big = _write(tmp_path, "big.twb", "<workbook>" + " " * 4096 + "</workbook>")
    with pytest.raises(tableau.TableauError, match="cap"):
        tableau._read_xml(big)
    small = _write(tmp_path, "small.twb", "<workbook>" + " " * 512 + "</workbook>")
    assert tableau._read_xml(small)[0][1].tag == "workbook"


Tests = pytest.cases(globals())
