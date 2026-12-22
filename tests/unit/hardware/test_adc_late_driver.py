"""The ADC driver may appear only after boneIO has started."""

import pytest

from boneio.hardware.analog import adc


def test_reader_works_once_the_driver_appears(tmp_path, monkeypatch):
    device = tmp_path / "iio:device0"
    monkeypatch.setattr(adc, "IIO_DEVICE_PATH", device)
    reader = adc.ADCReader()

    with pytest.raises(RuntimeError):
        reader.read_raw("AIN0")

    device.mkdir()
    (device / "in_voltage0_raw").write_text("2048\n")

    assert reader.read_raw("AIN0") == 2048
