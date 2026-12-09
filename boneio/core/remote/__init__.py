"""Remote device support for controlling external devices.

Supports multiple protocols:
- MQTT: Standard MQTT communication (boneIO Black, ESPHome, etc.)
- ESPHome API: Native ESPHome API via TCP/IP
- WLED: WLED HTTP JSON API for LED strips
- Zigbee2MQTT: Zigbee devices through a bridge on the same MQTT broker
- CAN: CAN bus communication (future)
- Lox: Lox UDP integration (future)
"""
