"""Tests de los clientes y utilidades del camino alternativo.

Cubre:

* ``app.alt.bencode``: bencode estricto, ``info_hash``, magnet y multi-fichero.
* ``app.alt.transmission``: JSON-RPC, 409 + session id, Basic auth, add/status.
* ``app.alt.exports``: ``safe_filename``, outbox eD2k/.torrent y escritura atómica.

Todo es offline: Transmission se prueba con ``httpx.MockTransport`` y los
ficheros con ``tempfile.TemporaryDirectory``. Son tests ``unittest`` compatibles
con pytest; se ejecutan con:

    /tmp/sdvenv/bin/python -m pytest dashboard/tests/test_alt_clients.py -q
"""

from __future__ import annotations

import base64
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import httpx

# Permite importar ``app.alt`` ejecutando pytest desde la raíz del repo.
DASHBOARD_DIR = Path(__file__).resolve().parents[1]
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

from app.alt.bencode import (  # noqa: E402
    PIECE_LENGTH,
    BencodeError,
    bdecode,
    bencode,
    make_torrent,
    parse_torrent,
    torrent_from_file,
)
from app.alt.exports import (  # noqa: E402
    read_outbox,
    safe_filename,
    write_ed2k_outbox,
    write_torrent,
)
from app.alt.transmission import (  # noqa: E402
    DEFAULT_STATUS_FIELDS,
    DEFAULT_URL,
    TransmissionClient,
    TransmissionError,
)


# ===========================================================================
# Bencode
# ===========================================================================

class BencodeTests(unittest.TestCase):
    def test_encode_primitives(self):
        self.assertEqual(bencode(0), b"i0e")
        self.assertEqual(bencode(42), b"i42e")
        self.assertEqual(bencode(-7), b"i-7e")
        self.assertEqual(bencode(b"hola"), b"4:hola")
        self.assertEqual(bencode(b""), b"0:")
        self.assertEqual(bencode("Película"), b"9:Pel\xc3\xadcula")
        self.assertEqual(bencode([]), b"le")
        self.assertEqual(bencode({}), b"de")
        self.assertEqual(bencode([1, b"a", "b"]), b"li1e1:a1:be")

    def test_dict_keys_sorted_by_bytes(self):
        value = {"b": 1, "a": 2, "á": 3, b"B": 4}
        # Orden de bytes: b"B" (0x42) < b"a" < b"b" < b"\xc3\xa1".
        expected = b"d1:Bi4e1:ai2e1:bi1e2:\xc3\xa1i3ee"
        self.assertEqual(bencode(value), expected)
        self.assertEqual(bdecode(expected), {b"B": 4, b"a": 2, b"b": 1, b"\xc3\xa1": 3})

    def test_roundtrip_nested(self):
        value = {
            b"info": {
                b"files": [{b"length": 12, b"path": [b"dir", b"a.mkv"]}],
                b"name": b"Serie",
            },
            b"list": [1, -2, b"x", {b"k": []}],
            b"zero": 0,
        }
        self.assertEqual(bdecode(bencode(value)), value)

    def test_encode_rejects_unsupported_types(self):
        bad_values = [
            None,
            1.5,
            True,
            False,
            object(),
            set(),
            (1, 2),
            {1: "x"},
            {(1,): "x"},
            {None: "x"},
            {b"a": None},
            {b"a": 1.0},
            {"a": True},
            [1, None],
        ]
        for value in bad_values:
            with self.subTest(value=value), self.assertRaises(BencodeError):
                bencode(value)

    def test_encode_rejects_duplicate_keys_after_encoding(self):
        with self.assertRaises(BencodeError):
            bencode({b"a": 1, "a": 2})

    def test_decode_primitives(self):
        self.assertEqual(bdecode(b"i0e"), 0)
        self.assertEqual(bdecode(b"i42e"), 42)
        self.assertEqual(bdecode(b"i-42e"), -42)
        self.assertEqual(bdecode(b"4:hola"), b"hola")
        self.assertEqual(bdecode(b"0:"), b"")
        self.assertEqual(bdecode(b"le"), [])
        self.assertEqual(bdecode(b"de"), {})
        self.assertEqual(bdecode(b"l1:ai1ee"), [b"a", 1])
        self.assertEqual(bdecode(b"d1:ai1e1:bi2ee"), {b"a": 1, b"b": 2})

    def test_decode_accepts_bytearray_and_rejects_non_bytes(self):
        self.assertEqual(bdecode(bytearray(b"i7e")), 7)
        self.assertEqual(bdecode(memoryview(b"1:a")), b"a")
        for bad in ("i1e", None, 5, [b"i1e"]):
            with self.subTest(bad=bad), self.assertRaises(BencodeError):
                bdecode(bad)  # type: ignore[arg-type]

    def test_decode_rejects_unsorted_dict_keys_by_default(self):
        # BEP 3 exige claves ordenadas por bytes; el modo estricto las rechaza.
        with self.assertRaises(BencodeError):
            bdecode(b"d1:bi1e1:ai2ee")
        with self.assertRaises(BencodeError):
            bdecode(b"d1:ald1:bi1e1:ai2eeee")  # desorden anidado
        # Se puede relajar explícitamente para torrents reales.
        self.assertEqual(
            bdecode(b"d1:bi1e1:ai2ee", strict_keys=False), {b"b": 1, b"a": 2}
        )

    def test_decode_rejects_malformed_data(self):
        malformed = [
            b"",              # vacío
            b"x",             # byte inicial inválido
            b"e",             # 'e' suelto
            b"ee",
            b"i",             # entero sin cerrar
            b"ie",            # entero vacío
            b"i-e",
            b"i1",            # sin 'e' final
            b"i1.5e",
            b"i+1e",
            b"i03e",          # cero inicial
            b"i-0e",          # -0
            b"i-03e",         # cero inicial tras signo
            b"i00e",
            b"i 1e",
            b"i1e ",          # byte sobrante
            b"1",             # cadena sin ':'
            b":a",            # longitud vacía
            b"a:b",           # longitud no numérica
            b"2:a",           # cadena truncada
            b"5:abc",
            b"01:a",          # cero inicial en longitud
            b"00:",
            b"-1:a",
            b"l",             # lista sin cerrar
            b"li1e",
            b"le1:x",         # bytes sobrantes
            b"d",             # diccionario sin cerrar
            b"d1:a",
            b"d1:a1:b",
            b"di1ei2ee",      # clave no cadena
            b"d1:ai1e1:ai2ee",  # clave duplicada
            b"d1:bi1e1:ai2ee",  # claves fuera de orden
            b"d1:ald1:bi1e1:ai2eeee",  # desorden en diccionario anidado
            b"d1:ae",         # valor 'e'
            b"d1:ai1eeextra",
            b"i1ei2e",        # dos valores raíz
            b"1:ab2:cd",
        ]
        for data in malformed:
            with self.subTest(data=data), self.assertRaises(BencodeError):
                bdecode(data)

    def test_decode_depth_limit(self):
        self.assertEqual(bdecode(b"l" * 100 + b"e" * 100)[0:0], [])
        with self.assertRaises(BencodeError):
            bdecode(b"l" * 300 + b"e" * 300)


# ===========================================================================
# .torrent / magnet
# ===========================================================================

class TorrentTests(unittest.TestCase):
    def test_single_file_roundtrip(self):
        name = "Película: El Niño (2024).mkv"
        payload = b"contenido de prueba" * 100
        trackers = [
            "http://tracker1.example:6969/announce",
            "http://tracker2.example/announce",
        ]
        data = make_torrent(
            name,
            payload,
            trackers,
            comment="Comentario de prueba",
            created_by="SeriesDash",
        )
        meta = parse_torrent(data)

        self.assertEqual(meta.name, name)
        self.assertEqual(meta.total_size, len(payload))
        self.assertEqual(meta.files, [{"path": name, "size": len(payload)}])
        self.assertFalse(meta.is_multi_file)
        self.assertEqual(meta.trackers, trackers)
        self.assertEqual(meta.comment, "Comentario de prueba")
        self.assertEqual(meta.created_by, "SeriesDash")
        self.assertRegex(meta.info_hash, r"^[0-9a-f]{40}$")

        info = {
            b"length": len(payload),
            b"name": name.encode("utf-8"),
            b"piece length": PIECE_LENGTH,
            b"pieces": hashlib.sha1(payload).digest(),
        }
        self.assertEqual(meta.info_hash, hashlib.sha1(bencode(info)).hexdigest())

    def test_magnet_format_and_no_duplicate_xt(self):
        name = "El Niño / 2x01"
        trackers = [
            "http://t1.example/announce",
            "http://t2.example:6969/announce",
        ]
        meta = parse_torrent(make_torrent(name, b"x" * 10, trackers))

        self.assertTrue(meta.magnet.startswith("magnet:?xt=urn:btih:" + meta.info_hash))
        self.assertEqual(meta.magnet.count("xt="), 1)
        query = parse_qs(urlsplit(meta.magnet).query)
        self.assertEqual(query["xt"], [f"urn:btih:{meta.info_hash}"])
        self.assertEqual(query["dn"], [name])
        self.assertEqual(query["xl"], ["10"])
        self.assertEqual(query["tr"], trackers)
        self.assertEqual(meta.magnet.count("&tr="), 2)
        # dn va percent-encoded (espacios, '/', paréntesis…).
        self.assertIn("dn=El%20Ni%C3%B1o%20%2F%202x01", meta.magnet)

    def test_trackers_dedup_and_nested_announce_list(self):
        info = {
            b"length": 3,
            b"name": b"x",
            b"piece length": 16384,
            b"pieces": b"",
        }
        document = {
            b"announce": b"http://a.example/announce",  # duplicado en announce-list
            b"announce-list": [
                [b"http://a.example/announce", b"http://b.example/announce"],
                [b"http://c.example/announce", b"http://b.example/announce"],
            ],
            b"info": info,
        }
        meta = parse_torrent(bencode(document))
        self.assertEqual(
            meta.trackers,
            [
                "http://a.example/announce",
                "http://b.example/announce",
                "http://c.example/announce",
            ],
        )
        self.assertEqual(meta.magnet.count("&tr="), 3)

    def test_trackers_from_flat_announce_list(self):
        info = {
            b"length": 1,
            b"name": b"x",
            b"piece length": 16384,
            b"pieces": b"",
        }
        document = {
            b"announce-list": [b"http://a.example/announce", b"http://b.example/announce"],
            b"info": info,
        }
        meta = parse_torrent(bencode(document))
        self.assertEqual(
            meta.trackers,
            ["http://a.example/announce", "http://b.example/announce"],
        )

    def test_multi_file(self):
        info = {
            b"files": [
                {
                    b"length": 100,
                    b"path": [b"Temporada 1", "Capítulo 01.mkv".encode("utf-8")],
                },
                {
                    b"length": 250,
                    b"path": [b"Temporada 1", "Capítulo 02.mkv".encode("utf-8")],
                },
                {b"length": 50, b"path": [b"extras", b"trailer.mp4"]},
            ],
            b"name": b"Serie Completa",
            b"piece length": 16384,
            b"pieces": b"\x00" * 20,
        }
        document = {
            b"announce": b"http://tracker.example/announce",
            b"info": info,
        }
        meta = parse_torrent(bencode(document))

        self.assertTrue(meta.is_multi_file)
        self.assertEqual(meta.name, "Serie Completa")
        self.assertEqual(meta.total_size, 400)
        self.assertEqual(meta.files[0], {"path": "Temporada 1/Capítulo 01.mkv", "size": 100})
        self.assertEqual(meta.files[1], {"path": "Temporada 1/Capítulo 02.mkv", "size": 250})
        self.assertEqual(meta.files[2], {"path": "extras/trailer.mp4", "size": 50})
        self.assertEqual(len(meta.files), 3)
        self.assertEqual(meta.info_hash, hashlib.sha1(bencode(info)).hexdigest())
        self.assertIn("&xl=400", meta.magnet)

    def test_info_hash_uses_exact_info_bencode_even_if_unsorted(self):
        # info con las claves desordenadas (name antes que length) y el raíz
        # también desordenado (info antes que announce).
        info_raw = (
            b"d"
            b"4:name4:test"
            b"6:lengthi5e"
            b"12:piece lengthi16384e"
            b"6:pieces0:"
            b"e"
        )
        tracker = b"http://tracker.example/announce"
        announce_field = b"8:announce" + str(len(tracker)).encode() + b":" + tracker
        raw = b"d4:info" + info_raw + announce_field + b"e"

        meta = parse_torrent(raw)
        self.assertEqual(meta.name, "test")
        self.assertEqual(meta.total_size, 5)
        self.assertEqual(meta.files, [{"path": "test", "size": 5}])
        self.assertFalse(meta.is_multi_file)
        self.assertEqual(meta.trackers, ["http://tracker.example/announce"])
        self.assertEqual(meta.info_hash, hashlib.sha1(info_raw).hexdigest())

        # Recodificar las claves ordenadas daría OTRO hash: por eso se usa el
        # substring exacto del bencode original.
        sorted_info = bencode(bdecode(info_raw, strict_keys=False))
        self.assertNotEqual(sorted_info, info_raw)
        self.assertNotEqual(meta.info_hash, hashlib.sha1(sorted_info).hexdigest())

        expected_xt = f"xt=urn:btih:{hashlib.sha1(info_raw).hexdigest()}"
        self.assertIn(expected_xt, meta.magnet)
        self.assertEqual(meta.magnet.count("xt="), 1)
        query = parse_qs(urlsplit(meta.magnet).query)
        self.assertEqual(query["dn"], ["test"])
        self.assertEqual(query["xl"], ["5"])
        self.assertEqual(query["tr"], ["http://tracker.example/announce"])

    def test_latin1_fallback_and_name_utf8_preference(self):
        latin_name = "Película".encode("latin-1")
        info = {
            b"length": 1,
            b"name": latin_name,
            b"piece length": 16384,
            b"pieces": b"",
        }
        meta = parse_torrent(bencode({b"info": info}))
        self.assertEqual(meta.name, "Película")

        info_utf8 = {
            b"length": 1,
            b"name": latin_name,
            b"name.utf-8": "Película".encode("utf-8"),
            b"piece length": 16384,
            b"pieces": b"",
        }
        meta_utf8 = parse_torrent(bencode({b"info": info_utf8}))
        self.assertEqual(meta_utf8.name, "Película")

    def test_multi_file_path_utf8_preference(self):
        info = {
            b"files": [
                {
                    b"length": 7,
                    b"path": [b"cap\xedtulo.mkv"],
                    b"path.utf-8": [b"cap\xc3\xadtulo.mkv"],
                }
            ],
            b"name": b"Serie",
            b"piece length": 16384,
            b"pieces": b"",
        }
        meta = parse_torrent(bencode({b"info": info}))
        self.assertEqual(meta.files, [{"path": "capítulo.mkv", "size": 7}])

    def test_parse_torrent_rejects_malformed_torrents(self):
        def torr(info):
            return bencode({b"info": info})

        cases = {
            "raíz no dict": bencode([1, 2]),
            "sin info": bencode({b"announce": b"http://x.example/announce"}),
            "info no dict": bencode({b"info": b"x"}),
            "sin name": torr({b"length": 1}),
            "name vacío": torr({b"name": b"", b"length": 1}),
            "name no bytes": torr({b"name": 5, b"length": 1}),
            "sin length": torr({b"name": b"x"}),
            "length negativo": torr({b"name": b"x", b"length": -1}),
            "length str": torr({b"name": b"x", b"length": b"1"}),
            "files vacío": torr({b"name": b"x", b"files": []}),
            "files no lista": torr({b"name": b"x", b"files": b"x"}),
            "file no dict": torr({b"name": b"x", b"files": [1]}),
            "file sin path": torr({b"name": b"x", b"files": [{b"length": 1}]}),
            "file path vacío": torr(
                {b"name": b"x", b"files": [{b"length": 1, b"path": []}]}
            ),
            "file path con ..": torr(
                {b"name": b"x", b"files": [{b"length": 1, b"path": [b"..", b"x"]}]}
            ),
            "file path con /": torr(
                {b"name": b"x", b"files": [{b"length": 1, b"path": [b"a/b"]}]}
            ),
            "file path con componente vacío": torr(
                {b"name": b"x", b"files": [{b"length": 1, b"path": [b"a", b""]}]}
            ),
            "file sin length": torr(
                {b"name": b"x", b"files": [{b"path": [b"a"]}]}
            ),
            "file length negativo": torr(
                {b"name": b"x", b"files": [{b"length": -2, b"path": [b"a"]}]}
            ),
        }
        for label, data in cases.items():
            with self.subTest(label=label), self.assertRaises(BencodeError):
                parse_torrent(data)

        for raw in (b"no bencode", b"", b"d4:infod6:lengthi1eee", b"i1e"):
            with self.subTest(raw=raw), self.assertRaises(BencodeError):
                parse_torrent(raw)

    def test_parse_torrent_requires_bytes(self):
        for bad in ("d4:infoe", None, 123):
            with self.subTest(bad=bad), self.assertRaises(BencodeError):
                parse_torrent(bad)  # type: ignore[arg-type]

    def test_make_torrent_pieces_and_multi_piece(self):
        payload = bytes(range(256)) * 1100  # 281 600 bytes > PIECE_LENGTH
        data = make_torrent("big.bin", payload)
        info = bdecode(data)[b"info"]

        self.assertEqual(info[b"piece length"], PIECE_LENGTH)
        self.assertEqual(info[b"length"], len(payload))
        expected_pieces = (
            hashlib.sha1(payload[:PIECE_LENGTH]).digest()
            + hashlib.sha1(payload[PIECE_LENGTH:]).digest()
        )
        self.assertEqual(info[b"pieces"], expected_pieces)
        self.assertEqual(len(info[b"pieces"]), 40)
        self.assertEqual(parse_torrent(data).total_size, len(payload))

    def test_make_torrent_custom_piece_length_and_empty_payload(self):
        data = make_torrent("x.bin", b"abcde", piece_length=2)
        info = bdecode(data)[b"info"]
        self.assertEqual(
            info[b"pieces"],
            hashlib.sha1(b"ab").digest()
            + hashlib.sha1(b"cd").digest()
            + hashlib.sha1(b"e").digest(),
        )
        empty = parse_torrent(make_torrent("vacío.bin", b""))
        self.assertEqual(empty.total_size, 0)
        self.assertEqual(empty.files, [{"path": "vacío.bin", "size": 0}])
        self.assertEqual(empty.info_hash, hashlib.sha1(bencode(bdecode(make_torrent("vacío.bin", b""))[b"info"])).hexdigest())

    def test_make_torrent_validation(self):
        with self.assertRaises(BencodeError):
            make_torrent("", b"x")
        with self.assertRaises(BencodeError):
            make_torrent("x", "no bytes")  # type: ignore[arg-type]
        with self.assertRaises(BencodeError):
            make_torrent("x", b"x", trackers=[123])  # type: ignore[list-item]
        with self.assertRaises(BencodeError):
            make_torrent("x", b"x", piece_length=0)
        with self.assertRaises(BencodeError):
            make_torrent("x", b"x", piece_length=True)  # type: ignore[arg-type]

    def test_torrent_from_file(self):
        data = make_torrent("Película.mkv", b"datos", ["http://t.example/announce"])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "archivo.torrent"
            path.write_bytes(data)
            meta = torrent_from_file(path)
            self.assertEqual(meta.name, "Película.mkv")
            self.assertEqual(meta.info_hash, parse_torrent(data).info_hash)
            self.assertEqual(torrent_from_file(str(path)).name, "Película.mkv")
            with self.assertRaises(FileNotFoundError):
                torrent_from_file(Path(tmp) / "no-existe.torrent")


# ===========================================================================
# Transmission
# ===========================================================================

_SESSION_HEADER = "X-Transmission-Session-Id"


def _rpc_response(arguments=None, *, result="success", status=200, headers=None):
    payload = {"result": result}
    if arguments is not None:
        payload["arguments"] = arguments
    return httpx.Response(status, json=payload, headers=headers)


class _Recorder:
    """Handler de ``httpx.MockTransport`` que apunta peticiones y sirve respuestas."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if not self.responses:
            raise AssertionError(f"Petición inesperada: {request.method} {request.url}")
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        if callable(item):
            return item(request)
        return item


class TransmissionTests(unittest.IsolatedAsyncioTestCase):
    async def _make(self, responses=(), **kwargs):
        recorder = _Recorder(responses)
        client = TransmissionClient(
            transport=httpx.MockTransport(recorder), **kwargs
        )
        self.addAsyncCleanup(client.close)
        return client, recorder

    # -- URL y protocolo ----------------------------------------------------

    async def test_url_normalization(self):
        cases = [
            (DEFAULT_URL, "http://127.0.0.1:9091/transmission/rpc"),
            ("http://host:9091", "http://host:9091/transmission/rpc"),
            ("http://host:9091/", "http://host:9091/transmission/rpc"),
            (
                "http://host:9091/transmission/rpc",
                "http://host:9091/transmission/rpc",
            ),
            (
                "http://host:9091/transmission/rpc/",
                "http://host:9091/transmission/rpc",
            ),
            ("http://host:9091/transmission", "http://host:9091/transmission/rpc"),
            ("host:9091", "http://host:9091/transmission/rpc"),
            (
                "https://host.example/prefix/transmission/rpc",
                "https://host.example/prefix/transmission/rpc",
            ),
        ]
        for url, expected in cases:
            with self.subTest(url=url):
                client, recorder = await self._make(
                    [_rpc_response({})], url=url
                )
                self.assertEqual(client.url, expected)
                self.assertEqual(client.endpoint, expected)
                await client.session()
                self.assertEqual(str(recorder.requests[0].url), expected)
                self.assertEqual(recorder.requests[0].method, "POST")

    async def test_rpc_path_custom(self):
        client, recorder = await self._make(
            [_rpc_response({})], url="http://host:9091", rpc_path="rpc"
        )
        self.assertEqual(client.url, "http://host:9091/rpc")
        await client.session()
        self.assertEqual(str(recorder.requests[0].url), "http://host:9091/rpc")

    async def test_invalid_urls(self):
        for bad in ("", "   ", "ftp://host:9091", "http://", "://x"):
            with self.subTest(url=bad), self.assertRaises(ValueError):
                TransmissionClient(url=bad)

    async def test_session_rpc_body(self):
        client, recorder = await self._make(
            [_rpc_response({"version": "4.0.6", "rpc-version": 17})]
        )
        result = await client.session()
        self.assertEqual(result, {"version": "4.0.6", "rpc-version": 17})

        request = recorder.requests[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.headers["content-type"], "application/json")
        self.assertEqual(request.headers["accept"], "application/json")
        self.assertEqual(
            json.loads(request.content), {"method": "session-get", "arguments": {}}
        )

    async def test_missing_arguments_returns_empty_dict(self):
        client, recorder = await self._make(
            [httpx.Response(200, json={"result": "success"})]
        )
        self.assertEqual(await client.session(), {})
        self.assertEqual(len(recorder.requests), 1)

    async def test_bad_arguments_type_raises(self):
        client, recorder = await self._make(
            [httpx.Response(200, json={"result": "success", "arguments": []})]
        )
        with self.assertRaises(TransmissionError):
            await client.session()

    # -- sesión 409 ---------------------------------------------------------

    async def test_409_retry_with_session_id(self):
        responses = [
            httpx.Response(409, headers={_SESSION_HEADER: "sess-abc"}),
            _rpc_response({"version": "4.0.6"}),
        ]
        client, recorder = await self._make(responses)

        result = await client.session()
        self.assertEqual(result, {"version": "4.0.6"})
        self.assertEqual(len(recorder.requests), 2)
        self.assertNotIn(_SESSION_HEADER.lower(), recorder.requests[0].headers)
        self.assertEqual(
            recorder.requests[1].headers[_SESSION_HEADER.lower()], "sess-abc"
        )
        # El reintento reenvía exactamente el mismo cuerpo.
        self.assertEqual(recorder.requests[0].content, recorder.requests[1].content)
        self.assertEqual(client.session_id, "sess-abc")

        # Las siguientes llamadas ya mandan la sesión sin volver a recibir 409.
        recorder.responses.append(_rpc_response({"ok": True}))
        self.assertEqual(await client.session(), {"ok": True})
        self.assertEqual(len(recorder.requests), 3)
        self.assertEqual(
            recorder.requests[2].headers[_SESSION_HEADER.lower()], "sess-abc"
        )

    async def test_409_mid_session_refreshes_once(self):
        responses = [
            httpx.Response(409, headers={_SESSION_HEADER: "s1"}),
            _rpc_response({"version": "4"}),
            httpx.Response(409, headers={_SESSION_HEADER: "s2"}),
            _rpc_response({"torrents": []}),
        ]
        client, recorder = await self._make(responses)

        await client.session()
        await client.torrents()

        self.assertEqual(client.session_id, "s2")
        self.assertEqual(len(recorder.requests), 4)
        self.assertNotIn(_SESSION_HEADER.lower(), recorder.requests[0].headers)
        self.assertEqual(recorder.requests[1].headers[_SESSION_HEADER.lower()], "s1")
        self.assertEqual(recorder.requests[2].headers[_SESSION_HEADER.lower()], "s1")
        self.assertEqual(recorder.requests[3].headers[_SESSION_HEADER.lower()], "s2")

    async def test_409_twice_raises(self):
        responses = [
            httpx.Response(409, headers={_SESSION_HEADER: "s1"}),
            httpx.Response(409, headers={_SESSION_HEADER: "s2"}),
        ]
        client, recorder = await self._make(responses)
        with self.assertRaises(TransmissionError) as ctx:
            await client.session()
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(len(recorder.requests), 2)
        self.assertEqual(recorder.requests[1].headers[_SESSION_HEADER.lower()], "s1")
        self.assertEqual(client.session_id, "s2")

    async def test_409_without_header_raises(self):
        client, recorder = await self._make([httpx.Response(409)])
        with self.assertRaises(TransmissionError) as ctx:
            await client.session()
        self.assertEqual(ctx.exception.status, 409)
        self.assertIn(_SESSION_HEADER, str(ctx.exception))
        self.assertEqual(len(recorder.requests), 1)
        self.assertIsNone(client.session_id)

    # -- autenticación ------------------------------------------------------

    async def test_basic_auth_including_409_retry(self):
        responses = [
            httpx.Response(409, headers={_SESSION_HEADER: "s1"}),
            _rpc_response({"version": "4.0.6"}),
        ]
        client, recorder = await self._make(
            responses, username="admin", password="secreto"
        )
        result = await client.session()
        self.assertEqual(result, {"version": "4.0.6"})
        self.assertEqual(len(recorder.requests), 2)
        expected = "Basic " + base64.b64encode(b"admin:secreto").decode("ascii")
        for request in recorder.requests:
            self.assertEqual(request.headers["authorization"], expected)
        self.assertEqual(recorder.requests[1].headers[_SESSION_HEADER.lower()], "s1")

    async def test_no_auth_without_username(self):
        client, recorder = await self._make(
            [_rpc_response({})], username="", password="secreto"
        )
        await client.session()
        self.assertNotIn("authorization", recorder.requests[0].headers)

    # -- add ----------------------------------------------------------------

    async def test_add_with_magnet(self):
        added = {
            "torrent-added": {
                "id": 7,
                "hashString": "a" * 40,
                "name": "El Niño 2x01",
            }
        }
        client, recorder = await self._make([_rpc_response(added)])
        magnet = "magnet:?xt=urn:btih:" + "a" * 40 + "&dn=El%20Ni%C3%B1o"

        result = await client.add(
            filename=magnet, download_dir="/downloads/series", paused=True
        )
        # add() devuelve el dict arguments tal cual (con torrent-added dentro).
        self.assertEqual(result, added)
        body = json.loads(recorder.requests[0].content)
        self.assertEqual(body["method"], "torrent-add")
        self.assertEqual(
            body["arguments"],
            {
                "filename": magnet,
                "download-dir": "/downloads/series",
                "paused": True,
            },
        )

    async def test_add_defaults(self):
        added = {"torrent-added": {"id": 1, "hashString": "b" * 40, "name": "x"}}
        client, recorder = await self._make([_rpc_response(added)])
        result = await client.add(filename="magnet:?xt=urn:btih:" + "b" * 40)
        self.assertEqual(result, added)
        self.assertEqual(
            json.loads(recorder.requests[0].content)["arguments"],
            {"filename": "magnet:?xt=urn:btih:" + "b" * 40, "paused": False},
        )

    async def test_add_duplicate(self):
        duplicate = {
            "torrent-duplicate": {
                "id": 3,
                "hashString": "c" * 40,
                "name": "Ya estaba",
            }
        }
        client, recorder = await self._make([_rpc_response(duplicate)])
        result = await client.add(filename="http://example.invalid/x.torrent")
        self.assertEqual(result, duplicate)
        self.assertEqual(result["torrent-duplicate"]["id"], 3)

    async def test_add_with_metainfo_base64(self):
        torrent = make_torrent("Película.mkv", b"datos del torrent")
        b64 = base64.b64encode(torrent).decode("ascii")
        added = {
            "torrent-added": {
                "id": 9,
                "hashString": "d" * 40,
                "name": "Película.mkv",
            }
        }
        client, recorder = await self._make([_rpc_response(added)])

        result = await client.add(metainfo_b64=b64, download_dir="/tmp/dl")
        self.assertEqual(result, added)
        body = json.loads(recorder.requests[0].content)
        self.assertEqual(body["method"], "torrent-add")
        self.assertEqual(
            body["arguments"],
            {"metainfo": b64, "download-dir": "/tmp/dl", "paused": False},
        )
        self.assertNotIn("filename", body["arguments"])
        self.assertEqual(base64.b64decode(body["arguments"]["metainfo"]), torrent)

    async def test_add_with_metainfo_raw_bytes_is_encoded(self):
        torrent = make_torrent("x.mkv", b"123")
        added = {"torrent-added": {"id": 2, "hashString": "e" * 40, "name": "x.mkv"}}
        client, recorder = await self._make([_rpc_response(added)])
        await client.add(metainfo_b64=torrent)  # type: ignore[arg-type]
        body = json.loads(recorder.requests[0].content)
        self.assertEqual(
            base64.b64decode(body["arguments"]["metainfo"]), torrent
        )

    async def test_add_requires_exactly_one_source(self):
        client, recorder = await self._make()
        bad_kwargs = [
            {},
            {"filename": "magnet:?xt=urn:btih:" + "a" * 40, "metainfo_b64": "Zm9v"},
            {"filename": "   "},
            {"metainfo_b64": "   "},
            {"filename": "magnet:?xt=urn:btih:" + "a" * 40, "download_dir": "  "},
        ]
        for kwargs in bad_kwargs:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                await client.add(**kwargs)
        self.assertEqual(recorder.requests, [])

    async def test_add_without_added_or_duplicate_raises(self):
        client, recorder = await self._make(
            [_rpc_response({"torrent-added": None, "torrent-duplicate": None})]
        )
        with self.assertRaises(TransmissionError) as ctx:
            await client.add(filename="magnet:?xt=urn:btih:" + "a" * 40)
        self.assertIn("torrent-added", str(ctx.exception))

    async def test_add_rpc_result_error_raises(self):
        client, recorder = await self._make(
            [_rpc_response(result="invalid or corrupt torrent file")]
        )
        with self.assertRaises(TransmissionError) as ctx:
            await client.add(filename="magnet:?xt=urn:btih:" + "a" * 40)
        exc = ctx.exception
        self.assertEqual(str(exc), "invalid or corrupt torrent file")
        self.assertEqual(exc.result, "invalid or corrupt torrent file")
        self.assertEqual(exc.status, 200)

    # -- torrents / status --------------------------------------------------

    async def test_status_uses_expected_fields(self):
        torrents = [
            {
                "id": 1,
                "hashString": "a" * 40,
                "name": "Serie 2x01",
                "status": 4,
                "percentDone": 0.5,
                "rateDownload": 1000,
                "rateUpload": 50,
                "error": 0,
                "errorString": "",
                "totalSize": 1000,
                "downloadDir": "/downloads",
            },
            {
                "id": 2,
                "hashString": "b" * 40,
                "name": "Película",
                "status": 0,
                "percentDone": 0.0,
                "rateDownload": 0,
                "rateUpload": 0,
                "error": 0,
                "errorString": "",
                "totalSize": 2000,
                "downloadDir": "/downloads",
            },
        ]
        client, recorder = await self._make(
            [
                _rpc_response({"torrents": torrents}),
                _rpc_response({"torrents": torrents[:1]}),
            ]
        )

        result = await client.status(ids=[1, 2])
        self.assertEqual(result, torrents)
        body = json.loads(recorder.requests[0].content)
        self.assertEqual(body["method"], "torrent-get")
        self.assertEqual(
            body["arguments"], {"ids": [1, 2], "fields": DEFAULT_STATUS_FIELDS}
        )
        self.assertEqual(
            DEFAULT_STATUS_FIELDS,
            [
                "id",
                "hashString",
                "name",
                "status",
                "percentDone",
                "rateDownload",
                "rateUpload",
                "error",
                "errorString",
                "totalSize",
                "downloadDir",
            ],
        )

        # Sin ids: no se manda la clave 'ids', pero sí los campos de estado.
        result_all = await client.status()
        self.assertEqual(result_all, torrents[:1])
        body_all = json.loads(recorder.requests[1].content)
        self.assertEqual(body_all["arguments"], {"fields": DEFAULT_STATUS_FIELDS})

    async def test_torrents_custom_fields_and_ids(self):
        client, recorder = await self._make(
            [
                _rpc_response({"torrents": [{"id": 5, "name": "x"}]}),
                _rpc_response({"torrents": []}),
                _rpc_response({"torrents": [{"id": 9}]}),
            ]
        )

        result = await client.torrents(ids=[5], fields=["id", "name"])
        self.assertEqual(result, [{"id": 5, "name": "x"}])
        self.assertEqual(
            json.loads(recorder.requests[0].content)["arguments"],
            {"ids": [5], "fields": ["id", "name"]},
        )

        # Sin ids ni fields: arguments vacío (Transmission usa sus defaults).
        self.assertEqual(await client.torrents(), [])
        self.assertEqual(json.loads(recorder.requests[1].content)["arguments"], {})

        # Un int suelto en ids se acepta como [id].
        self.assertEqual(await client.torrents(ids=9), [{"id": 9}])
        self.assertEqual(
            json.loads(recorder.requests[2].content)["arguments"], {"ids": [9]}
        )

    async def test_torrents_missing_or_bad_list(self):
        client, recorder = await self._make(
            [_rpc_response({}), _rpc_response({"torrents": "no-es-lista"})]
        )
        self.assertEqual(await client.torrents(), [])
        with self.assertRaises(TransmissionError):
            await client.torrents()

    # -- errores HTTP / red / cierre ----------------------------------------

    async def test_http_error_raises(self):
        client, recorder = await self._make(
            [httpx.Response(500, text="fallo interno del daemon")]
        )
        with self.assertRaises(TransmissionError) as ctx:
            await client.session()
        self.assertEqual(ctx.exception.status, 500)
        self.assertIn("500", str(ctx.exception))
        self.assertIn("fallo interno del daemon", str(ctx.exception))

    async def test_http_auth_error_raises(self):
        client, recorder = await self._make([httpx.Response(401, text="Unauthorized")])
        with self.assertRaises(TransmissionError) as ctx:
            await client.session()
        self.assertEqual(ctx.exception.status, 401)
        self.assertIn("401", str(ctx.exception))

    async def test_invalid_json_raises(self):
        client, recorder = await self._make(
            [httpx.Response(200, text="<html>no es JSON</html>")]
        )
        with self.assertRaises(TransmissionError) as ctx:
            await client.session()
        self.assertEqual(ctx.exception.status, 200)
        self.assertIn("JSON", str(ctx.exception))

    async def test_network_error_wrapped(self):
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("conexión rechazada", request=request)

        async with TransmissionClient(
            "http://host:9091", transport=httpx.MockTransport(handler)
        ) as client:
            with self.assertRaises(TransmissionError) as ctx:
                await client.session()
        self.assertIsNone(ctx.exception.status)
        self.assertIn("conectar", str(ctx.exception))
        self.assertIn("conexión rechazada", str(ctx.exception))

    async def test_context_manager_and_close(self):
        recorder = _Recorder([_rpc_response({"ok": True})])
        client = TransmissionClient(transport=httpx.MockTransport(recorder))
        async with client:
            self.assertEqual(await client.session(), {"ok": True})
        self.assertTrue(client._client.is_closed)
        await client.close()  # idempotente
        await client.aclose()


# ===========================================================================
# Exports / outbox
# ===========================================================================

class ExportsTests(unittest.TestCase):
    # -- safe_filename ------------------------------------------------------

    def test_safe_filename_accents_and_punctuation(self):
        self.assertEqual(
            safe_filename("Película: El Niño (2024).mkv"),
            "Pelicula_El_Nino_2024.mkv",
        )
        self.assertEqual(
            safe_filename("Mi Serie 2x01 [1080p].mkv"), "Mi_Serie_2x01_1080p.mkv"
        )
        self.assertEqual(safe_filename("ÁÉÍÓÚÜÑ ç"), "AEIOUUN_c")
        self.assertEqual(safe_filename("Película.MKV"), "Pelicula.MKV")
        self.assertEqual(safe_filename("archivo.tar.gz"), "archivo.tar.gz")
        # «ª» se descompone en «a» con NFKD; los guiones sueltos se colapsan.
        self.assertEqual(
            safe_filename("Dexter - 2ª Temporada [4k]"), "Dexter_2a_Temporada_4k"
        )

    def test_safe_filename_removes_paths(self):
        cases = {
            "../../etc/passwd": "etc_passwd",
            "..\\..\\Windows\\System32\\cmd.exe": "Windows_System32_cmd.exe",
            "a/b/c.mkv": "a_b_c.mkv",
            "/etc/passwd": "etc_passwd",
            "C:\\Users\\x\\file.mkv": "C_Users_x_file.mkv",
            "./oculto.mkv": "oculto.mkv",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                safe = safe_filename(raw)
                self.assertEqual(safe, expected)
                self.assertNotIn("..", safe)
                self.assertNotIn("/", safe)
                self.assertNotIn("\\", safe)
                self.assertTrue(safe)
                self.assertLessEqual(len(safe), 120)

    def test_safe_filename_empty_and_fallback(self):
        for raw in ("", "   ", "...", "....", "///", "\\\\", "🎬🔥", None, "\x00\x01"):
            with self.subTest(raw=raw):
                self.assertEqual(safe_filename(raw), "descarga")
        self.assertEqual(safe_filename("...", max_len=3), "des")

    def test_safe_filename_never_has_dotdot_or_double_separators(self):
        for raw in (
            "a..b",
            "a...b.mkv",
            "..",
            "....",
            "a/../b",
            "a\\.\\b",
            "a__b",
            "a  b",
            "a._.b",
            "serie...2x01..mkv",
        ):
            with self.subTest(raw=raw):
                safe = safe_filename(raw)
                self.assertNotIn("..", safe)
                self.assertNotIn("/", safe)
                self.assertNotIn("\\", safe)
                self.assertFalse(safe.startswith((".", "_", "-")), safe)
                self.assertFalse(safe.endswith((".", "_", "-")), safe)

    def test_safe_filename_max_length_keeps_extension(self):
        long_name = "Una Serie Muy Larga " * 20 + "2x01.mkv"
        safe = safe_filename(long_name, max_len=40)
        self.assertEqual(len(safe), 40)
        self.assertTrue(safe.endswith(".mkv"))
        self.assertFalse(safe.endswith(("_", ".", "-")))

        plain = safe_filename("x" * 200, max_len=30)
        self.assertEqual(plain, "x" * 30)

        with_ext = safe_filename("y" * 100 + ".torrent", max_len=20)
        self.assertEqual(len(with_ext), 20)
        self.assertTrue(with_ext.endswith(".torrent"))

        # Si la extensión no cabe, se recorta el nombre sin pasarse de max_len.
        tiny = safe_filename("y" * 100 + ".torrent", max_len=4)
        self.assertLessEqual(len(tiny), 4)
        self.assertTrue(tiny)

    def test_safe_filename_invalid_max_len(self):
        for bad in (0, -5, "abc", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                safe_filename("x", max_len=bad)  # type: ignore[arg-type]

    def test_safe_filename_accepts_bytes(self):
        self.assertEqual(
            safe_filename("Película.mkv".encode("utf-8")), "Pelicula.mkv"
        )

    # -- write_ed2k_outbox --------------------------------------------------

    def test_write_ed2k_outbox(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "outbox"
            links = [
                "ed2k://|file|Película 2x01 [1080p].mkv|123456789|ABCDEF0123456789ABCDEF0123456789|/",
                "ed2k://|file|Película 2x02 [1080p].mkv|123456790|ABCDEF0123456789ABCDEF012345678A|/",
            ]
            path = write_ed2k_outbox(out, "El Instituto 2x01", links)

            self.assertEqual(path, out / "El_Instituto_2x01.ed2k")
            self.assertTrue(path.is_file())
            self.assertEqual(path.read_text(encoding="utf-8"), "\n".join(links) + "\n")
            self.assertTrue(path.read_bytes().endswith(b"\n"))
            # Sin temporales residuales.
            self.assertEqual([p.name for p in out.iterdir()], ["El_Instituto_2x01.ed2k"])

            # Sobrescribe de forma atómica.
            new_links = ["ed2k://|file|otro.mkv|1|0123456789ABCDEF0123456789ABCDEF|/"]
            path2 = write_ed2k_outbox(out, "El Instituto 2x01", new_links)
            self.assertEqual(path2, path)
            self.assertEqual(path.read_text(encoding="utf-8"), new_links[0] + "\n")
            self.assertEqual([p.name for p in out.iterdir()], ["El_Instituto_2x01.ed2k"])

    def test_write_ed2k_outbox_utf8_and_escapes(self):
        with tempfile.TemporaryDirectory() as tmp:
            links = [
                "ed2k://|file|Película «El Niño» 2x01.mkv|42|0123456789ABCDEF0123456789ABCDEF|/",
                "ed2k://|file|a%20b|c|d|/",
            ]
            path = write_ed2k_outbox(tmp, "Película: El Niño", links)
            self.assertEqual(path.name, "Pelicula_El_Nino.ed2k")
            self.assertEqual(path.read_bytes().decode("utf-8"), "\n".join(links) + "\n")
            self.assertEqual(read_outbox(tmp)[0]["links"], links)

    def test_write_ed2k_outbox_blank_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_ed2k_outbox(tmp, "vacío", ["", "  ", "\n"])
            self.assertEqual(path.read_text(encoding="utf-8"), "")
            self.assertEqual(read_outbox(tmp)[0]["links"], [])

    def test_write_ed2k_outbox_rejects_bad_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                write_ed2k_outbox(
                    tmp,
                    "x",
                    ["ed2k://|file|a|1|H|/\ned2k://|file|b|1|H|/"],
                )
            with self.assertRaises(TypeError):
                write_ed2k_outbox(tmp, "x", "ed2k://|file|a|1|H|/")
            with self.assertRaises(TypeError):
                write_ed2k_outbox(tmp, "x", [123])
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_output_stays_inside_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "outbox"
            path = write_ed2k_outbox(root, "../../etc/passwd", ["ed2k://|file|a|1|H|/"])
            self.assertEqual(path.parent.resolve(), root.resolve())
            self.assertEqual(path.name, "etc_passwd.ed2k")
            self.assertNotIn("..", path.name)
            self.assertEqual([p.name for p in root.iterdir()], ["etc_passwd.ed2k"])

    # -- write_torrent ------------------------------------------------------

    def test_write_torrent(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "outbox"
            data = make_torrent("Película 2x01.mkv", b"datos", ["http://t.example/announce"])
            path = write_torrent(out, "El Instituto 2x01", data)

            self.assertEqual(path, out / "El_Instituto_2x01.torrent")
            self.assertEqual(path.read_bytes(), data)
            self.assertEqual(parse_torrent(path.read_bytes()).name, "Película 2x01.mkv")
            self.assertEqual([p.name for p in out.iterdir()], ["El_Instituto_2x01.torrent"])

            # No duplica .torrent si el nombre ya lo trae.
            path2 = write_torrent(out, "otro.torrent", data)
            self.assertEqual(path2.name, "otro.torrent")

            # Sobrescribe y conserva los bytes binarios exactos.
            data2 = make_torrent("Otra", b"zz")
            write_torrent(out, "otro.torrent", data2)
            self.assertEqual(path2.read_bytes(), data2)
            self.assertEqual(
                [p.name for p in out.iterdir() if p.name.endswith(".tmp")], []
            )

    def test_write_torrent_accepts_bytearray_and_rejects_str(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = make_torrent("x.mkv", b"abc")
            path = write_torrent(tmp, "x", bytearray(data))  # type: ignore[arg-type]
            self.assertEqual(path.read_bytes(), data)
            with self.assertRaises(TypeError):
                write_torrent(tmp, "y", "no bytes")  # type: ignore[arg-type]

    # -- atomicidad ---------------------------------------------------------

    def test_atomic_failure_leaves_no_temp_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "outbox"
            with mock.patch(
                "app.alt.exports.os.replace", side_effect=OSError("fallo simulado")
            ):
                with self.assertRaises(OSError):
                    write_ed2k_outbox(out, "Serie", ["ed2k://|file|a|1|H|/"])
            self.assertTrue(out.is_dir())
            self.assertEqual(list(out.iterdir()), [])

            with mock.patch(
                "app.alt.exports.os.replace", side_effect=OSError("fallo simulado")
            ):
                with self.assertRaises(OSError):
                    write_torrent(out, "Serie", make_torrent("a.mkv", b"x"))
            self.assertEqual(list(out.iterdir()), [])

            # El outbox sigue siendo utilizable después del fallo.
            path = write_torrent(out, "Serie", make_torrent("a.mkv", b"x"))
            self.assertTrue(path.is_file())
            self.assertEqual([p.name for p in out.iterdir()], ["Serie.torrent"])

    def test_atomic_overwrite_keeps_old_file_until_replace(self):
        # Si os.replace falla al sobrescribir, el contenido anterior sigue intacto.
        with tempfile.TemporaryDirectory() as tmp:
            path = write_ed2k_outbox(tmp, "Serie", ["ed2k://|file|viejo|1|H|/"])
            old = path.read_bytes()
            with mock.patch(
                "app.alt.exports.os.replace", side_effect=OSError("fallo simulado")
            ):
                with self.assertRaises(OSError):
                    write_ed2k_outbox(tmp, "Serie", ["ed2k://|file|nuevo|1|H|/"])
            self.assertEqual(path.read_bytes(), old)
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["Serie.ed2k"])

    # -- read_outbox --------------------------------------------------------

    def test_read_outbox(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "outbox"
            self.assertEqual(read_outbox(out), [])  # todavía no existe

            links = ["ed2k://|file|a.mkv|1|0123456789ABCDEF0123456789ABCDEF|/"]
            ed2k_path = write_ed2k_outbox(out, "Serie 2x01", links)
            torrent_data = make_torrent("Película.mkv", b"abc")
            torrent_path = write_torrent(out, "Película", torrent_data)

            # Ruido que debe ignorarse.
            (out / "notas.txt").write_text("hola", encoding="utf-8")
            (out / ".oculto.ed2k").write_text("x", encoding="utf-8")
            (out / "roto.tmp").write_bytes(b"x")

            entries = read_outbox(out)
            self.assertEqual(
                [entry["filename"] for entry in entries],
                ["Pelicula.torrent", "Serie_2x01.ed2k"],
            )
            by_type = {entry["type"]: entry for entry in entries}

            ed2k_entry = by_type["ed2k"]
            self.assertEqual(ed2k_entry["name"], "Serie_2x01")
            self.assertEqual(ed2k_entry["filename"], "Serie_2x01.ed2k")
            self.assertEqual(ed2k_entry["path"], str(ed2k_path))
            self.assertEqual(ed2k_entry["links"], links)
            self.assertEqual(ed2k_entry["size_bytes"], ed2k_path.stat().st_size)
            self.assertRegex(
                ed2k_entry["mtime"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"
            )

            torrent_entry = by_type["torrent"]
            self.assertEqual(torrent_entry["name"], "Pelicula")
            self.assertEqual(torrent_entry["filename"], "Pelicula.torrent")
            self.assertEqual(torrent_entry["path"], str(torrent_path))
            self.assertEqual(torrent_entry["links"], [])
            self.assertEqual(torrent_entry["size_bytes"], len(torrent_data))

    def test_read_outbox_ignores_hidden_and_non_outbox(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / ".temporal.tmp").write_text("x", encoding="utf-8")
            (out / "leeme.md").write_text("x", encoding="utf-8")
            (out / "carpeta.ed2k").mkdir()
            self.assertEqual(read_outbox(out), [])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
