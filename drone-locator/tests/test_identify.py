from dronelocator.identify import Identifier

ID = Identifier()


def test_dji_serial():
    i = ID.identify(uas_id="1581F5FKD22940C0B1A7", id_type="serial", ua_type="Helicopter or multirotor")
    assert i.manufacturer == "DJI" and i.confidence >= 0.85 and not i.broadcast_module


def test_dji_product_type_gives_model():
    i = ID.identify(product_type=70, dji_serial="37QDK7G0021XYZ", macs=["60:60:1F:12:34:56"], ssids=["DJI-Mini"])
    assert i.manufacturer == "DJI" and i.model == "Mini SE" and i.confidence > 0.95


def test_broadcast_module_flagged():
    i = ID.identify(uas_id="1596A3G7H2K9XQ1", id_type="serial", ua_type="Aeroplane (fixed wing)")
    assert i.broadcast_module and i.manufacturer is None
    assert i.label() == "Aeroplane (fixed wing)"


def test_unknown_serial_and_session_id():
    assert ID.identify(uas_id="9999F123456789ABCDE", id_type="serial").manufacturer is None
    assert ID.identify(uas_id="1581F123", id_type="session").manufacturer is None


def test_ssid_and_rf_label():
    assert ID.identify(ssids=["TELLO-ABC123"]).model == "Tello"
    assert ID.identify(rf_labels=["ocusync-2.4"]).manufacturer == "DJI"


def test_conflicting_clues_lower_confidence():
    agree = ID.identify(macs=["90:03:B7:00:00:01"], ssids=["ANAFI-123"])
    conflict = ID.identify(macs=["90:03:B7:00:00:01"], ssids=["DJI-123"])
    assert agree.manufacturer == "Parrot" and agree.confidence > conflict.confidence
