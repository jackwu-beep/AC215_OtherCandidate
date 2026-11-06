import httpx


def identity_token(audience):
    response = httpx.get('http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/identity',
        params={'audience': audience}, headers={'Metadata-Flavor': 'Google'}, timeout=5, trust_env=False)
    response.raise_for_status()
    if not response.text.strip():
        raise ValueError('service_identity_unavailable')
    return response.text
