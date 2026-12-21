"""HTML attachments stay with their original messages when conversation history is rewound."""
import base64
import re
import struct
import zlib

import pytest

from umivo import export, session
from umivo.runtime.agent import Agent


def png(color):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00" + bytes(color))) + chunk(b"IEND", b""))


@pytest.mark.parametrize("rewinds,expected", [
    ([], [0, 1, 2, 3]),
    ([1], [0, 3]),
    ([0], [3]),
    ([1, 0], [3]),
])
def test_html_export_keeps_images_with_messages_after_rewind(tmp_path, rewinds, expected):
    images = [png(color) for color in [(255, 0, 0), (0, 0, 255), (255, 255, 0), (0, 255, 0)]]
    d = session.create(tmp_path, interactive=True)
    agent = Agent(d)
    export.store_image(d, images[0])
    agent.journal("user", text="first", images=1)
    for image in images[1:3]:
        export.store_image(d, image)
    agent.journal("user", text="second", images=2)
    for users in rewinds:
        agent.journal("rewind", users=users)
    export.store_image(d, images[3])
    agent.journal("user", text="replacement", images=1)

    page = export.export_html(d)
    embedded = [base64.b64decode(value) for value in re.findall(r'src="data:image/png;base64,([^"]+)"', page)]
    assert embedded == [images[index] for index in expected]
    assert len(export.stored_images(d)) == 4  # Rewind retains the original attachments on disk.
    messages = re.findall(r'<div class="you">([^<]*)</div>', page)
    assert ("second" in messages) == (not rewinds)
    assert ("first" in messages) == (0 not in rewinds)
