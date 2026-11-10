import base64
import unittest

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
