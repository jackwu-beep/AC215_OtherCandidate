# Synthetic eBay Browse fixtures

`listing.json` and `group.json` are hand-authored test responses with synthetic
seller names, IDs, prices and descriptions. They are not captured live listings.
Image URLs are intercepted by `FakeBrowse` in `test/test_ebay.py` and return the
existing bundled battery/front-photo fixtures. Requests never reach those URLs.

The fixtures test connector behavior, source preservation and assessment inputs;
they do not measure extraction accuracy on real listings. The Production smoke
check is separate and uses only the user's selected public listing.
