from io import BytesIO
import subprocess
import unittest
from unittest.mock import patch

import httpx
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject

from inspectbeforebuy_api.research_sources import SourceBackend, SourceError


class PDFSourceTests(unittest.TestCase):
    def backend(self, body, mime='application/pdf'):
        return SourceBackend(transport=httpx.MockTransport(lambda request: httpx.Response(200,
            headers={'content-type': mime}, content=body)),
            resolver=lambda *a, **k: [(None, None, None, None, ('8.8.8.8', 443))])

    def document(self, encrypted=False):
        writer = PdfWriter()
        page = writer.add_blank_page(width=300, height=200)
        font = DictionaryObject({NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'),
            NameObject('/BaseFont'): NameObject('/Helvetica')})
        page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): writer._add_object(font)})})
        stream = DecodedStreamObject()
        stream.set_data(b'BT /F1 12 Tf 20 100 Td (ThinkPad T14 memory specification: 16 GB.) Tj ET')
        page[NameObject('/Contents')] = writer._add_object(stream)
        if encrypted:
            writer.encrypt('fixture-password')
        output = BytesIO()
        writer.write(output)
        return output.getvalue()

    def test_pdf_text_is_read_with_raw_provenance_and_excerpt_scope(self):
        body = self.document()
        result = self.backend(body).read_source('https://psref.lenovo.com/spec.pdf')
        source = result['sources'][0]
        self.assertIn('16 GB', source['text'])
        self.assertEqual(source['kind'], 'manufacturer_spec')
        self.assertEqual(source['content_scope'], 'pdf_text_excerpt')
        self.assertFalse(source['exhaustive'])
        self.assertTrue(source['raw_sha256'])

    def test_encrypted_or_broken_pdf_is_explicitly_unavailable(self):
        for raw in [b'%PDF invalid', self.document(encrypted=True)]:
            with self.assertRaisesRegex(SourceError, 'pdf_parse_failed'):
                self.backend(raw).read_source('https://public.test/manual.pdf')

    def test_pdf_parser_timeout_is_bounded(self):
        with patch('inspectbeforebuy_api.research_sources.subprocess.run', side_effect=subprocess.TimeoutExpired('fixture', 10)):
            with self.assertRaisesRegex(SourceError, 'pdf_parse_unavailable'):
                self.backend(b'%PDF').read_source('https://public.test/manual.pdf')

    def test_javascript_title_only_page_is_not_source_evidence(self):
        with self.assertRaisesRegex(SourceError, 'source_body_unavailable'):
            self.backend(b'<html><head><title>Product - Example</title></head><body><script>loadApp()</script></body></html>',
                'text/html').read_source('https://public.test/product')
