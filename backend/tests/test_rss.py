from xml.etree.ElementTree import Element, fromstring, tostring

from app.services.rss import node


def test_xml_10_text_filters_invalid_controls_without_markup():
    root = Element("root")
    text = "<script>&\x00\x01\ud800\ufffe\t\n中文😀"
    node(root, "description", text)
    result = fromstring(tostring(root, encoding="utf-8"))
    assert result.findtext("description") == "<script>&����\t\n中文😀"
    assert result.find("description/script") is None
