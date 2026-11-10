import base64
import binascii
from pathlib import PurePath

import streamlit as st


PHOTO_MAX_BYTES = 4 * 1024 * 1024
PHOTO_EXTENSIONS = ('png', 'jpg', 'jpeg')
PHOTO_SIZE_ERROR = f'Choose a photo up to {PHOTO_MAX_BYTES:,} bytes (4 MiB).'
PHOTO_TYPE_ERROR = 'Choose a PNG, JPG, or JPEG photo.'
PHOTO_UPLOAD_HINT = f'PNG, JPG, or JPEG, up to {PHOTO_MAX_BYTES:,} bytes (4 MiB).'

_picker = st.components.v2.component(
    'goal_photo_picker',
    html="""
    <div class="photo-picker" role="group">
      <label for="photo-file"></label>
      <input id="photo-file" type="file" hidden>
      <button type="button" data-upload>Upload</button>
      <span data-selected role="status"></span>
      <button type="button" data-remove hidden>Remove</button>
    </div>
    """,
    css="""
    .photo-picker {
      padding: .75rem;
      border-radius: .5rem;
      background: var(--st-secondary-background-color);
    }
    label { display: block; margin-bottom: .45rem; }
    button {
      font: inherit;
      color: inherit;
      background: var(--st-background-color);
      border: 1px solid var(--st-border-color, #888);
      border-radius: .5rem;
      padding: .35rem .75rem;
      cursor: pointer;
    }
    [data-selected] { margin-inline: .5rem; overflow-wrap: anywhere; }
    """,
    js="""
    export default function ({ parentElement, data, setStateValue }) {
      const group = parentElement.querySelector(".photo-picker");
      const input = group.querySelector("input");
      const remove = group.querySelector("[data-remove]");
      group.setAttribute("aria-label", data.label);
      group.querySelector("label").textContent = data.label;
      group.querySelector("[data-selected]").textContent = data.selected;
      remove.hidden = !data.selected;
      let generation = 0;

      function select(file) {
        if (!file) return;
        const current = ++generation;
        const extension = file.name.split(".").pop().toLowerCase();
        if (!file.name.includes(".") || !data.extensions.includes(extension)) {
          setStateValue("selection", { error: data.typeError });
          return;
        }
        if (file.size > data.maxBytes) {
          setStateValue("selection", { error: data.sizeError });
          return;
        }
        const reader = new FileReader();
        reader.onload = () => {
          if (current !== generation) return;
          setStateValue("selection", { name: file.name, encoded: reader.result.split(",")[1] });
        };
        reader.onerror = () => {
          if (current === generation) setStateValue("selection", { error: "This photo could not be read." });
        };
        reader.readAsDataURL(file);
      }

      group.querySelector("[data-upload]").onclick = () => input.click();
      input.onchange = () => {
        select(input.files[0]);
        input.value = "";
      };
      group.ondragover = (event) => event.preventDefault();
      group.ondrop = (event) => {
        event.preventDefault();
        select(event.dataTransfer.files[0]);
      };
      remove.onclick = () => {
        ++generation;
        setStateValue("selection", null);
      };
      return () => { ++generation; };
    }
    """,
)


def decode_photo_upload(name, encoded):
    if PurePath(name).suffix.lower().lstrip('.') not in PHOTO_EXTENSIONS:
        raise ValueError(PHOTO_TYPE_ERROR)
    if len(encoded) > ((PHOTO_MAX_BYTES + 2) // 3) * 4:
        raise ValueError(PHOTO_SIZE_ERROR)
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError('This photo could not be read.') from None
    if not raw:
        raise ValueError('This photo is empty.')
    if len(raw) > PHOTO_MAX_BYTES:
        raise ValueError(PHOTO_SIZE_ERROR)
    return raw


def photo_upload(label, key):
    previous = (st.session_state.get(key) or {}).get('selection') or {}
    result = _picker(
        key=key,
        data={
            'label': label,
            'selected': previous.get('name', ''),
            'maxBytes': PHOTO_MAX_BYTES,
            'extensions': PHOTO_EXTENSIONS,
            'sizeError': PHOTO_SIZE_ERROR,
            'typeError': PHOTO_TYPE_ERROR,
        },
        default={'selection': None},
        on_selection_change=lambda: None,
    )
    selection = result.selection
    if not selection:
        return None, None, None
    error = selection.get('error')
    if error:
        return None, None, error
    encoded = selection.get('encoded', '')
    try:
        return encoded, decode_photo_upload(selection.get('name', ''), encoded), None
    except ValueError as exc:
        return None, None, str(exc)
