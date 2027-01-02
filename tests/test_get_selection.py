"""SES-08 ``get_selection`` against a fake PCB editor, plus the kipy decoding path."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from google.protobuf.any_pb2 import Any as AnyProto
from kipy.board_types import FootprintInstance, Pad
from kipy.proto.board import board_types_pb2
from kipy.proto.common.commands import editor_commands_pb2 as ed
from kipy.proto.common.types import KiCadObjectType, base_types_pb2

from openkonnect.backend import SELECTION_KINDS, BoardRef, KipyBackend
from openkonnect.backend_readers import _boxes, _describe, _read_selection
from openkonnect.tools.get_selection import describe_selection, get_selection

from .conftest import EditorFake, FakeBackend, make_session


def run(backend, **kw):
    return make_session(backend).run_tool(lambda s: get_selection(s, **kw))


def test_empty_selection_is_an_ordinary_result():
    r = run(EditorFake())
    assert r["ok"] is True
    assert r["empty"] is True
    assert r["count"] == 0
    assert r["footprints"] == r["pads"] == r["nets"] == r["other"] == []
    assert r["undescribed"] == {"count": 0, "by_type": {}}
    assert r["bbox"] is None
    assert r["frame_offset"]["x_mm"] == 100.0 and r["frame_offset"]["y_mm"] == 50.0


def test_mixed_selection_gives_file_level_references():
    fake = EditorFake()
    fake.selected = [fake.id_of("R1"), fake.id_of("R2.1"), "trk-2"]
    r = run(fake)
    assert r["ok"] is True, r
    assert r["footprints"] == ["R1"]
    assert r["pads"] == ["R2.1"]
    # Nets of the selected pad and track; footprint nets are listed separately.
    assert r["nets"] == ["VIN"]
    assert r["nets_of_footprints"] == ["GND", "VIN"]
    [track] = r["other"]
    assert track["kind"] == "track"
    assert track["net"] == "VIN"
    assert track["layer"] == "F.Cu"
    assert track["id"] == "trk-2"
    assert track["id_scope"] == "session"
    assert track["no_file_reference"] is True
    # Union of R1 (108.5..111.5, 59.4..60.6), pad R2.1 and the y=57 track.
    b = r["bbox"]
    assert b["frame"] == "file"
    assert (b["x0_mm"], b["y0_mm"]) == (108.5, 56.875)
    assert (b["x1_mm"], b["y1_mm"]) == (119.5, 60.6)
    assert r["count"] == 3
    assert "geometry" not in r


def test_frame_offset_lets_callers_convert_to_board_frame():
    fake = EditorFake()
    fake.selected = [fake.id_of("R1")]
    r = run(fake, include_geometry=True)
    off = r["frame_offset"]
    assert off["present"] is True
    pos = r["geometry"]["R1"]["position_mm"]
    assert pos == {"frame": "file", "x_mm": 110.0, "y_mm": 60.0}
    # board = file - offset: R1 sits 10 mm right of and 10 mm below the outline corner.
    assert (pos["x_mm"] - off["x_mm"], pos["y_mm"] - off["y_mm"]) == (10.0, 10.0)


def test_no_outline_means_no_board_frame():
    fake = EditorFake()
    fake.index = dict(fake.index, outline_nm=None)
    r = run(fake)
    assert r["frame_offset"]["present"] is False


def test_undescribed_items_are_counted_not_dropped():
    fake = EditorFake(undescribed={"kiapi.board.types.Generator": 2})
    fake.selected = [fake.id_of("R3")]
    r = run(fake)
    assert r["ok"] is True
    assert r["empty"] is False
    assert r["undescribed"] == {"count": 2, "by_type": {"kiapi.board.types.Generator": 2}}
    assert r["count"] == 3
    assert r["footprints"] == ["R3"]


def test_kind_filter_is_passed_through_and_validated():
    fake = EditorFake()
    fake.selected = [fake.id_of("R1"), "trk-1"]
    r = run(fake, kinds=["track"])
    assert r["ok"] is True
    assert r["kinds"] == ["track"]
    assert r["footprints"] == []
    assert [o["kind"] for o in r["other"]] == ["track"]

    bad = run(EditorFake(), kinds=["footprint", "teapot"])
    assert bad["ok"] is False
    assert bad["error"]["code"] == "invalid_argument"
    assert bad["error"]["details"]["unknown"] == ["teapot"]


def test_empty_kinds_list_is_no_filter():
    # Characterization, provisional until #142 rules what an empty filter value
    # means: kinds=[] is the same as omitting the argument, unlike refs=[] in
    # list_footprints.
    fake = EditorFake()
    fake.selected = [fake.id_of("R1"), "trk-1"]
    r = run(fake, kinds=[])
    assert r["ok"] is True
    assert "kinds" not in r
    assert r["footprints"] == ["R1"]
    assert [o["kind"] for o in r["other"]] == ["track"]


def test_kinds_type_errors_keep_message_and_details():
    for bad in (5, [1], ["footprint", 2]):
        r = run(EditorFake(), kinds=bad)
        assert r["error"]["code"] == "invalid_argument", bad
        assert r["error"]["message"] == "kinds must be a list of item kinds."
        assert r["error"]["details"] == {"allowed": list(SELECTION_KINDS)}


def test_no_board_open_is_no_document():
    r = run(EditorFake(open_boards=[[]]))
    assert r["ok"] is False
    assert r["error"]["code"] == "no_document"


def test_unreachable_never_reads_the_selection():
    backend = FakeBackend()
    r = make_session(backend, sockets=[], running=False).run_tool(get_selection)
    assert r["ok"] is False
    assert r["error"]["code"] == "kicad_not_running"
    assert "selection" not in backend.calls


# -- the kipy side: real protobuf messages through the backend's decoder ----------


class ProtoClient:
    """Stands in for kipy's KiCadClient: answers one request type with a canned reply."""

    def __init__(self, replies):
        self.replies = replies
        self.sent = []

    def send(self, command, response_type):
        self.sent.append(command)
        return self.replies[response_type]


def _packed(msg):
    a = AnyProto()
    a.Pack(msg)
    return a


def test_read_selection_counts_items_kipy_cannot_decode():
    track = board_types_pb2.Track()
    track.id.value = "trk-a"
    track.layer = board_types_pb2.BoardLayer.BL_F_Cu
    track.net.name = "VIN"
    fp = board_types_pb2.FootprintInstance()
    fp.id.value = "fp-a"
    fp.reference_field.text.text.text = "U7"
    # A message type kipy has no wrapper for, as a newer KiCad might send.
    odd = base_types_pb2.KIID(value="x")
    reply = ed.SelectionResponse(items=[_packed(track), _packed(fp), _packed(odd)])
    client = ProtoClient({ed.SelectionResponse: reply})
    doc = base_types_pb2.DocumentSpecifier()

    items, undescribed = _read_selection(client, doc, [])
    assert [kind for _, kind in items] == ["track", "footprint"]
    assert undescribed == {"kiapi.common.types.KIID": 1}
    assert isinstance(client.sent[0], ed.GetSelection)

    [(track_item, track_kind), (fp_item, fp_kind)] = items
    t = _describe(track_item, track_kind, {})
    assert t == {"id": "trk-a", "kind": "track", "net": "VIN", "layer": "F.Cu"}
    f = _describe(fp_item, fp_kind, {})
    assert f["ref"] == "U7"


def test_boxes_keep_the_item_to_box_pairing():
    track = board_types_pb2.Track()
    track.id.value = "trk-a"
    via = board_types_pb2.Via()
    via.id.value = "via-b"
    from kipy.board_types import Track, Via

    resp = ed.GetBoundingBoxResponse()
    # KiCad answers only for items that have a box; here the via only.
    resp.items.add(value="via-b")
    box = resp.boxes.add()
    box.position.x_nm, box.position.y_nm = 1_000, 2_000
    box.size.x_nm, box.size.y_nm = 300, 400
    client = ProtoClient({ed.GetBoundingBoxResponse: resp})
    out = _boxes(client, base_types_pb2.DocumentSpecifier(), [Track(track), Via(via)])
    assert out == {"via-b": {"x0_nm": 1_000, "y0_nm": 2_000, "x1_nm": 1_300, "y1_nm": 2_400}}


#: Every supported kind with the ``KiCadObjectType`` its filter sends and the protobuf
#: message KiCad answers with, in the ``error.details.allowed`` order.
EVERY_KIND = (
    ("footprint", KiCadObjectType.KOT_PCB_FOOTPRINT, board_types_pb2.FootprintInstance),
    ("pad", KiCadObjectType.KOT_PCB_PAD, board_types_pb2.Pad),
    ("track", KiCadObjectType.KOT_PCB_TRACE, board_types_pb2.Track),
    ("arc", KiCadObjectType.KOT_PCB_ARC, board_types_pb2.Arc),
    ("via", KiCadObjectType.KOT_PCB_VIA, board_types_pb2.Via),
    ("zone", KiCadObjectType.KOT_PCB_ZONE, board_types_pb2.Zone),
    ("shape", KiCadObjectType.KOT_PCB_SHAPE, board_types_pb2.BoardGraphicShape),
    ("text", KiCadObjectType.KOT_PCB_TEXT, board_types_pb2.BoardText),
    ("textbox", KiCadObjectType.KOT_PCB_TEXTBOX, board_types_pb2.BoardTextBox),
    ("field", KiCadObjectType.KOT_PCB_FIELD, board_types_pb2.Field),
    ("dimension", KiCadObjectType.KOT_PCB_DIMENSION, board_types_pb2.Dimension),
    ("barcode", KiCadObjectType.KOT_PCB_BARCODE, board_types_pb2.Barcode),
    ("reference_image", KiCadObjectType.KOT_PCB_REFERENCE_IMAGE, board_types_pb2.ReferenceImage),
    ("group", KiCadObjectType.KOT_PCB_GROUP, board_types_pb2.Group),
)


def _every_kind_items():
    """One packed message per supported kind, its id set to the kind's name where that is a KIID.

    A field's id is a ``FieldId``, not a KIID, which is why the backend gives it no session ID.
    """
    packed = []
    for kind, _, message in EVERY_KIND:
        msg = message()
        if isinstance(msg.id, base_types_pb2.KIID):
            msg.id.value = kind
        packed.append(_packed(msg))
    return packed


def test_read_selection_decodes_every_supported_kind():
    # A message type kipy has no wrapper for rides along: counted, not decoded.
    odd = base_types_pb2.KIID(value="x")
    reply = ed.SelectionResponse(items=[*_every_kind_items(), _packed(odd)])
    client = ProtoClient({ed.SelectionResponse: reply})

    items, undescribed = _read_selection(client, base_types_pb2.DocumentSpecifier(), [])

    assert tuple(kind for kind, _, _ in EVERY_KIND) == SELECTION_KINDS
    assert [kind for _, kind in items] == [kind for kind, _, _ in EVERY_KIND]
    assert undescribed == {"kiapi.common.types.KIID": 1}


class Board:
    """The kipy ``Board`` calls the selection and index paths make, over real messages."""

    def __init__(self, footprints=(), pads=()) -> None:
        self.footprints = list(footprints)
        self.pads = list(pads)

    def get_footprints(self):
        return list(self.footprints)

    def get_pads(self):
        return list(self.pads)

    def get_tracks(self):
        return []

    def get_vias(self):
        return []

    def get_zones(self):
        return []

    def get_nets(self):
        return []

    def get_items(self, types):
        return []


def _backend(board, replies):
    """A ``KipyBackend`` over ``board`` whose client answers from ``replies``; no socket."""
    backend = KipyBackend.__new__(KipyBackend)
    backend._kicad = SimpleNamespace(_client=ProtoClient(replies))
    backend._board = lambda ref: board
    return backend


def _footprint(ref, fp_id, pads):
    """A ``FootprintInstance`` at (110, 60) mm whose definition pads are (id, number, net)."""
    msg = board_types_pb2.FootprintInstance()
    msg.id.value = fp_id
    msg.reference_field.text.text.text = ref
    msg.layer = board_types_pb2.BoardLayer.BL_F_Cu
    msg.position.x_nm, msg.position.y_nm = 110_000_000, 60_000_000
    for pad_id, number, net in pads:
        pad = board_types_pb2.Pad()
        pad.id.value = pad_id
        pad.number = number
        pad.net.name = net
        msg.definition.items.add().Pack(pad)
    return FootprintInstance(msg)


def _pad(pad_id, number, net, x_nm, y_nm):
    """A live board pad, as ``Board.get_pads`` returns it."""
    msg = board_types_pb2.Pad()
    msg.id.value = pad_id
    msg.number = number
    msg.net.name = net
    msg.position.x_nm, msg.position.y_nm = x_nm, y_nm
    return Pad(msg)


def _boxes_reply(boxes):
    """A GetBoundingBox reply pairing each item KIID with its (x, y, width, height) in nm."""
    resp = ed.GetBoundingBoxResponse()
    for kiid, (x, y, w, h) in boxes.items():
        resp.items.add(value=kiid)
        box = resp.boxes.add()
        box.position.x_nm, box.position.y_nm = x, y
        box.size.x_nm, box.size.y_nm = w, h
    return resp


def _board_ref():
    return BoardRef(None, "board.kicad_pcb", handle=base_types_pb2.DocumentSpecifier())


#: Every geometry a graphic shape and every style a dimension can carry in the IPC API.
SHAPE_VARIANTS = ("segment", "arc", "circle", "rectangle", "polygon", "bezier")
DIMENSION_VARIANTS = ("aligned", "orthogonal", "radial", "leader", "center")


def test_every_shape_and_dimension_variant_is_described_alike():
    packed, expected, boxes = [], [], {}

    def add(msg, kind, net):
        n = len(packed)
        packed.append(_packed(msg))
        boxes[msg.id.value] = (n * 1_000, n * 2_000, 300, 400)
        expected.append(
            {
                "id": msg.id.value,
                "kind": kind,
                "net": net,
                "layer": "F.Cu" if kind == "shape" else "Dwgs.User",
                "bbox_nm": {
                    "x0_nm": n * 1_000,
                    "y0_nm": n * 2_000,
                    "x1_nm": n * 1_000 + 300,
                    "y1_nm": n * 2_000 + 400,
                },
            }
        )

    for variant in SHAPE_VARIANTS:
        shape = board_types_pb2.BoardGraphicShape(layer=board_types_pb2.BoardLayer.BL_F_Cu)
        shape.id.value = f"shape-{variant}"
        shape.net.name = f"NET_{variant}"
        getattr(shape.shape, variant).SetInParent()
        add(shape, "shape", f"NET_{variant}")
    for variant in DIMENSION_VARIANTS:
        dimension = board_types_pb2.Dimension(layer=board_types_pb2.BoardLayer.BL_Dwgs_User)
        dimension.id.value = f"dimension-{variant}"
        getattr(dimension, variant).SetInParent()
        add(dimension, "dimension", None)
    # A message type kipy has no wrapper for rides along: counted, not described.
    odd = _packed(base_types_pb2.KIID(value="x"))
    backend = _backend(
        Board(),
        {
            ed.SelectionResponse: ed.SelectionResponse(items=[*packed, odd]),
            ed.GetBoundingBoxResponse: _boxes_reply(boxes),
        },
    )
    ref = _board_ref()
    sent = backend._kicad._client.sent
    kinds = ["shape", "dimension"]
    filter_types = [KiCadObjectType.KOT_PCB_SHAPE, KiCadObjectType.KOT_PCB_DIMENSION]

    data = backend.selection(ref, kinds)

    assert data["items"] == expected
    assert data["undescribed"] == {"kiapi.common.types.KIID": 1}
    [selection_request, box_request] = sent
    assert isinstance(selection_request, ed.GetSelection)
    assert list(selection_request.types) == filter_types
    assert selection_request.header.document == ref.handle
    assert isinstance(box_request, ed.GetBoundingBox)
    assert box_request.header.document == ref.handle
    assert box_request.mode == ed.BoundingBoxMode.BBM_ITEM_ONLY
    assert [k.value for k in box_request.items] == list(boxes)

    r = describe_selection(data)
    assert r["count"] == len(packed) + 1
    assert r["nets"] == sorted(f"NET_{v}" for v in SHAPE_VARIANTS)
    assert [(o["id"], o["kind"]) for o in r["other"]] == [(e["id"], e["kind"]) for e in expected]

    sent.clear()

    assert backend.selected_ids(ref, kinds) == list(boxes)
    assert backend.selected_ids(ref, ["shape"]) == [f"shape-{v}" for v in SHAPE_VARIANTS]
    assert backend.selected_ids(ref) == list(boxes)
    assert [list(request.types) for request in sent] == [filter_types, filter_types[:1], []]


@pytest.mark.parametrize(
    ("kinds", "expected"),
    [(["footprint"], ["fp-r1"]), (None, ["fp-r1", "pad-1"]), ([], ["fp-r1", "pad-1"])],
)
def test_selected_ids_reads_only_get_selection(monkeypatch, kinds, expected):
    fp = _footprint("R1", "fp-r1", ())
    pad = _pad("pad-1", "1", "GND", 0, 0)
    reply = ed.SelectionResponse(
        items=[_packed(fp.proto), _packed(pad.proto), _packed(board_types_pb2.FootprintInstance())]
    )
    backend = _backend(None, {ed.SelectionResponse: reply})

    def forbid_definition(fp):
        raise AssertionError("reading selected IDs accessed the footprint definition")

    monkeypatch.setattr(FootprintInstance, "definition", property(forbid_definition))
    ref = _board_ref()
    assert backend.selected_ids(ref, kinds) == expected
    [request] = backend._kicad._client.sent
    assert isinstance(request, ed.GetSelection)
    assert request.header.document == ref.handle
    assert list(request.types) == ([KiCadObjectType.KOT_PCB_FOOTPRINT] if kinds else [])


def test_selected_ids_sends_each_kinds_enum_in_caller_order():
    # The selected-ID-only path shares the table: what it asks for is what it decodes.
    reply = ed.SelectionResponse(items=_every_kind_items())
    backend = _backend(None, {ed.SelectionResponse: reply})
    ref = _board_ref()
    sent = backend._kicad._client.sent

    # Every kind goes out as its own enum, and the reply is narrowed to the asked kinds.
    # A field has no KIID of its own, so it is the one kind without a session ID.
    every = [kind for kind, _, _ in EVERY_KIND]
    assert backend.selected_ids(ref, every) == [k for k in every if k != "field"]
    assert list(sent[-1].types) == [object_type for _, object_type, _ in EVERY_KIND]

    # A caller's order is kept going out; the IDs come back in KiCad's reply order.
    assert backend.selected_ids(ref, ["group", "arc", "footprint"]) == ["footprint", "arc", "group"]
    assert list(sent[-1].types) == [
        KiCadObjectType.KOT_PCB_GROUP,
        KiCadObjectType.KOT_PCB_ARC,
        KiCadObjectType.KOT_PCB_FOOTPRINT,
    ]


def test_selection_readers_classify_each_decoded_item_once(monkeypatch):
    from openkonnect import backend_readers as readers_mod

    every = [kind for kind, _, _ in EVERY_KIND]
    odd = _packed(base_types_pb2.KIID(value="x"))
    backend = _backend(
        Board(),
        {
            ed.SelectionResponse: ed.SelectionResponse(items=[*_every_kind_items(), odd]),
            ed.GetBoundingBoxResponse: _boxes_reply({"track": (1_000, 2_000, 3_000, 4_000)}),
        },
    )
    classified = []
    real_kind_of = readers_mod._kind_of

    def spy(item):
        classified.append(item)
        return real_kind_of(item)

    monkeypatch.setattr(readers_mod, "_kind_of", spy)
    ref = _board_ref()
    sent = backend._kicad._client.sent
    filter_types = [KiCadObjectType.KOT_PCB_TRACE, KiCadObjectType.KOT_PCB_VIA]

    data = backend.selection(ref, ["track", "via"])

    assert [(i["kind"], i["id"]) for i in data["items"]] == [
        (kind, None if kind == "field" else kind) for kind in every
    ]
    assert data["undescribed"] == {"kiapi.common.types.KIID": 1}
    assert [i["bbox_nm"] for i in data["items"] if i["kind"] == "track"] == [
        {"x0_nm": 1_000, "y0_nm": 2_000, "x1_nm": 4_000, "y1_nm": 6_000}
    ]
    assert len(classified) == len(EVERY_KIND)
    [selection_request, box_request] = sent
    assert isinstance(selection_request, ed.GetSelection)
    assert selection_request.header.document == ref.handle
    assert list(selection_request.types) == filter_types
    assert isinstance(box_request, ed.GetBoundingBox)
    assert box_request.header.document == ref.handle
    assert [k.value for k in box_request.items] == [kind for kind in every if kind != "field"]

    classified.clear()
    sent.clear()

    assert backend.selected_ids(ref, ["track", "via"]) == ["track", "via"]
    assert len(classified) == len(EVERY_KIND)
    [request] = sent
    assert isinstance(request, ed.GetSelection)
    assert request.header.document == ref.handle
    assert list(request.types) == filter_types


def test_selected_footprint_reports_the_pad_nets_kipy_sent_with_it():
    r1 = _footprint("R1", "fp-r1", (("pad-r1-1", "1", "DEF-1"), ("pad-r1-2", "2", "DEF-2")))
    live = _pad("pad-r1-1", "1", "LIVE-1", 109_000_000, 60_000_000)
    replies = {
        ed.SelectionResponse: ed.SelectionResponse(items=[_packed(r1.proto), _packed(live.proto)]),
        ed.GetBoundingBoxResponse: _boxes_reply(
            {
                "fp-r1": (108_500_000, 59_400_000, 3_000_000, 1_200_000),
                "pad-r1-1": (108_500_000, 59_400_000, 1_000_000, 1_200_000),
            }
        ),
    }
    backend = _backend(Board([r1], [live]), replies)

    data = backend.selection(_board_ref())

    [fp] = [i for i in data["items"] if i["kind"] == "footprint"]
    assert fp["pads"] == [
        {"id": "pad-r1-1", "number": "1", "net": "DEF-1"},
        {"id": "pad-r1-2", "number": "2", "net": "DEF-2"},
    ]
    r = describe_selection(data)
    assert r["footprints"] == ["R1"]
    assert r["pads"] == ["R1.1"]
    assert r["nets"] == ["LIVE-1"]
    assert r["nets_of_footprints"] == ["DEF-1", "DEF-2"]


def test_selection_does_not_decode_the_lay02_details(monkeypatch):
    from openkonnect import backend_readers as readers_mod

    r1 = _footprint("R1", "fp-r1", (("pad-r1-1", "1", "DEF-1"), ("pad-r1-2", "2", "DEF-2")))
    live = _pad("pad-r1-1", "1", "LIVE-1", 109_000_000, 60_000_000)
    replies = {
        ed.SelectionResponse: ed.SelectionResponse(items=[_packed(r1.proto), _packed(live.proto)]),
        ed.GetBoundingBoxResponse: _boxes_reply(
            {
                "fp-r1": (108_500_000, 59_400_000, 3_000_000, 1_200_000),
                "pad-r1-1": (108_500_000, 59_400_000, 1_000_000, 1_200_000),
            }
        ),
    }
    backend = _backend(Board([r1], [live]), replies)

    def no_details(fp):
        raise AssertionError("the selection path decoded the LAY-02 details")

    monkeypatch.setattr(readers_mod, "_footprint_details", no_details)

    data = backend.selection(_board_ref())

    r = describe_selection(data)
    assert r["footprints"] == ["R1"]
    assert r["pads"] == ["R1.1"]
    assert r["nets"] == ["LIVE-1"]
    assert r["nets_of_footprints"] == ["DEF-1", "DEF-2"]
    assert "geometry" not in r
    g = describe_selection(data, include_geometry=True)
    assert g["geometry"]["R1"] == {
        "kind": "footprint",
        "position_mm": {"frame": "file", "x_mm": 110.0, "y_mm": 60.0},
        "bbox_mm": {
            "frame": "file",
            "x0_mm": 108.5,
            "y0_mm": 59.4,
            "x1_mm": 111.5,
            "y1_mm": 60.6,
            "width_mm": 3.0,
            "height_mm": 1.2,
        },
        "layer": "F.Cu",
    }
    assert g["geometry"]["R1.1"] == {
        "kind": "pad",
        "position_mm": {"frame": "file", "x_mm": 109.0, "y_mm": 60.0},
        "bbox_mm": {
            "frame": "file",
            "x0_mm": 108.5,
            "y0_mm": 59.4,
            "x1_mm": 109.5,
            "y1_mm": 60.6,
            "width_mm": 1.0,
            "height_mm": 1.2,
        },
    }


def test_index_pads_are_the_live_pads_and_no_definition_net_is_read(monkeypatch):
    from openkonnect import backend_readers as readers_mod

    r1 = _footprint("R1", "fp-r1", (("pad-r1-1", "1", "DEF-1"), ("pad-r1-2", "2", "DEF-2")))
    r2 = _footprint("R2", "fp-r2", (("pad-r2-1", "1", "DEF-3"),))
    live = [
        _pad("pad-r1-1", "1", "LIVE-1", 109_000_000, 60_000_000),
        _pad("pad-r1-2", "2", "LIVE-2", 111_000_000, 60_000_000),
    ]
    reply = _boxes_reply(
        {
            "fp-r1": (108_500_000, 59_400_000, 3_000_000, 1_200_000),
            "pad-r1-1": (108_500_000, 59_400_000, 1_000_000, 1_200_000),
            "pad-r1-2": (110_500_000, 59_400_000, 1_000_000, 1_200_000),
        }
    )
    backend = _backend(Board([r1, r2], live), {ed.GetBoundingBoxResponse: reply})
    nets_read = []
    real_net_name = readers_mod._net_name

    def spy(net):
        nets_read.append(real_net_name(net))
        return nets_read[-1]

    monkeypatch.setattr(readers_mod, "_net_name", spy)

    index = backend.board_index(_board_ref())

    fps = {fp["ref"]: fp for fp in index["footprints"]}
    assert list(fps) == ["R1", "R2"]
    assert fps["R1"]["bbox_nm"] == {
        "x0_nm": 108_500_000,
        "y0_nm": 59_400_000,
        "x1_nm": 111_500_000,
        "y1_nm": 60_600_000,
    }
    assert fps["R1"]["pads"] == [
        {
            "id": "pad-r1-1",
            "kind": "pad",
            "net": "LIVE-1",
            "layer": None,
            "ref": "R1",
            "pad": "1",
            "position_nm": {"x": 109_000_000, "y": 60_000_000},
            "bbox_nm": {
                "x0_nm": 108_500_000,
                "y0_nm": 59_400_000,
                "x1_nm": 109_500_000,
                "y1_nm": 60_600_000,
            },
        },
        {
            "id": "pad-r1-2",
            "kind": "pad",
            "net": "LIVE-2",
            "layer": None,
            "ref": "R1",
            "pad": "2",
            "position_nm": {"x": 111_000_000, "y": 60_000_000},
            "bbox_nm": {
                "x0_nm": 110_500_000,
                "y0_nm": 59_400_000,
                "x1_nm": 111_500_000,
                "y1_nm": 60_600_000,
            },
        },
    ]
    assert fps["R2"]["pads"] == []
    assert fps["R2"]["bbox_nm"] is None
    assert nets_read == ["LIVE-1", "LIVE-2"]


def test_board_index_decodes_neither_lay02_details_nor_the_outline(monkeypatch):
    from openkonnect import backend_readers as readers_mod

    r1 = _footprint("R1", "fp-r1", (("pad-r1-1", "1", "DEF-1"), ("pad-r1-2", "2", "DEF-2")))
    backend = _backend(Board([r1]), {ed.GetBoundingBoxResponse: _boxes_reply({})})

    def no_details(fp):
        raise AssertionError("board_index decoded the LAY-02 details")

    def no_outline(board):
        raise AssertionError("board_index measured the Edge.Cuts outline")

    monkeypatch.setattr(readers_mod, "_footprint_details", no_details)
    monkeypatch.setattr(readers_mod, "_edge_outline", no_outline)

    index = backend.board_index(_board_ref())

    assert set(index) == {"footprints", "copper", "nets"}
    [fp] = index["footprints"]
    assert fp["ref"] == "R1"
    assert "pads" in fp and "bbox_nm" in fp
    lay02_keys = {"value", "library_id", "orientation_deg", "locked", "attributes", "fields"}
    assert not lay02_keys & set(fp)


def test_footprints_reader_makes_only_the_two_lay02_requests(monkeypatch):
    from kipy.proto.common.types import KiCadObjectType

    r1 = _footprint("R1", "fp-r1", (("pad-r1-1", "1", "DEF-1"), ("pad-r1-2", "2", "DEF-2")))
    live = _pad("pad-r1-1", "1", "LIVE-1", 109_000_000, 60_000_000)
    board = Board([r1], [live])
    backend = _backend(board, {})

    def forbidden(name):
        def fail(*args):
            raise AssertionError(f"the footprints reader called Board.{name}")

        return fail

    for name in ("get_pads", "get_tracks", "get_vias", "get_zones", "get_nets"):
        monkeypatch.setattr(board, name, forbidden(name))
    reads = []
    real_get_footprints, real_get_items = board.get_footprints, board.get_items

    def spy_footprints():
        reads.append("get_footprints")
        return real_get_footprints()

    def spy_get_items(types):
        reads.append(("get_items", list(types)))
        return real_get_items(types)

    monkeypatch.setattr(board, "get_footprints", spy_footprints)
    monkeypatch.setattr(board, "get_items", spy_get_items)

    data = backend.footprints(_board_ref())

    assert reads == ["get_footprints", ("get_items", [KiCadObjectType.KOT_PCB_SHAPE])]
    assert backend._kicad._client.sent == []
    assert set(data) == {"footprints", "outline_nm"}
    assert data["outline_nm"] is None
    [fp] = data["footprints"]
    assert fp["id"] == "fp-r1"
    assert fp["ref"] == "R1"
    assert fp["pad_count"] == 2
    assert "pads" not in fp and "bbox_nm" not in fp


def test_footprints_reader_carries_the_lay02_details():
    fp = board_types_pb2.FootprintInstance()
    fp.id.value = "fp-a"
    fp.reference_field.text.text.text = "U7"
    fp.value_field.text.text.text = "STM32"
    fp.orientation.value_degrees = 90.0
    fp.locked = base_types_pb2.LockedState.LS_LOCKED
    fp.layer = board_types_pb2.BoardLayer.BL_B_Cu
    fp.definition.id.library_nickname = "Package_QFP"
    fp.definition.id.entry_name = "LQFP-48"
    fp.attributes.do_not_populate = True
    fp.attributes.mounting_style = board_types_pb2.FootprintMountingStyle.FMS_SMD
    extra = fp.definition.items.add()
    extra.Pack(board_types_pb2.Field(name="MPN", text=board_types_pb2.BoardText()))
    backend = _backend(Board([FootprintInstance(fp)]), {})

    [d] = backend.footprints(_board_ref())["footprints"]

    assert d["id"] == "fp-a"
    assert d["ref"] == "U7"
    assert d["value"] == "STM32"
    assert d["library_id"] == "Package_QFP:LQFP-48"
    assert d["orientation_deg"] == 90.0
    assert d["locked"] is True
    assert d["layer"] == "B.Cu"
    assert d["attributes"]["do_not_populate"] is True
    assert d["attributes"]["mounting"] == "smd"
    assert d["attributes"]["exclude_from_bom"] is False
    assert d["fields"] == {}
    assert d["pad_count"] == 0
