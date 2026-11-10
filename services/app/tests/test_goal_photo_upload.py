import base64
import unittest

from streamlit.testing.v1 import AppTest

from inspectbeforebuy_app.photo_upload import decode_photo_upload


class GoalPhotoUploadTests(unittest.TestCase):
    def test_supported_extensions_at_size_limit(self):
        raw = b'0' * 4_194_304
        encoded = base64.b64encode(raw).decode()
        for name in ('photo.png', 'photo.jpg', 'photo.jpeg', 'phone.screen.JPG'):
            with self.subTest(name=name):
                self.assertEqual(decode_photo_upload(name, encoded), raw)

    def test_rejects_one_byte_over_limit(self):
        encoded = base64.b64encode(b'0' * 4_194_305).decode()
        with self.assertRaisesRegex(ValueError, '4,194,304 bytes'):
            decode_photo_upload('photo.jpg', encoded)

    def test_rejects_unsupported_or_unreadable_files(self):
        for name in ('photo.png.exe', 'photo.heic', 'jpg'):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'JPEG'):
                decode_photo_upload(name, 'eA==')
        with self.assertRaisesRegex(ValueError, 'could not be read'):
            decode_photo_upload('photo.png', '?')

    def test_picker_mounts_in_separate_streamlit_runtimes(self):
        source = '''from inspectbeforebuy_app.photo_upload import photo_upload
photo_upload("Photo of the offered unit", "photo")
photo_upload("Evidence attachment", "evidence")
'''
        for _ in range(2):
            self.assertFalse(AppTest.from_string(source).run().exception)
