# Auto Trueplay API investigation

Checked on 20 December 2026 against the selected Move 2. Playback and microphone settings were left unchanged by the probe.

| Interface | Observation | Conclusion |
| --- | --- | --- |
| RenderingControl GetRoomCalibrationStatus | Enabled=0, Available=0 | Does not confirm Auto Trueplay off |
| DeviceProperties initial event | MicEnabled=1, RoomCalibrationState=4, AvailableRoomCalibration=null | Raw microphone and calibration values are readable. The meaning of 4 for Auto Trueplay is unverified |
| RenderingControl initial event | sonar_calibration_available=0 | Does not identify automatic tuning state |
| ZoneGroupTopology | RoomCalibrationState=4, MicEnabled=0 on the selected physical UID | Microphone value differs from the event reading. Do not combine these values into an automatic tuning indicator |
| Local discovery /info | API 1.55.0, control API 3.8.0, Trueplay SDK 6, MICROPHONE_SWITCH capability | Describes capabilities and versions |
| Local secure WebSocket API on 1443 | Reviewed an open-source client. It uses TLS and an API key. Default HTTPS validation failed for the speaker certificate | No authenticated Trueplay request was performed. No API credentials for this integration are configured |
| Official cloud Control API | Public documentation index contains no Trueplay command. OAuth requires a registered integration and user consent | No cloud login or cloud query performed |

## Remaining validation

Auto Trueplay was enabled, then disabled in the Sonos mobile app without changing the microphone setting. The before/after comparison yielded the same values.

| Reading | Auto Trueplay on | Auto Trueplay off |
| --- | --- | --- |
| DeviceProperties event RoomCalibrationState | 4 | 4 |
| DeviceProperties event MicEnabled | 1 | 1 |
| AvailableRoomCalibration | null | null |
| RenderingControl event sonar_calibration_available | 0 | 0 |
| Topology RoomCalibrationState | 4 | 4 |
| Topology MicEnabled | 0 | 0 |
| GetRoomCalibrationStatus Enabled / Available | 0 / 0 | 0 / 0 |

Initial event subscriptions were established separately for the two readings through a normal Windows launcher. No field in this comparison distinguished the setting. MicEnabled is insufficient to identify Auto Trueplay. Auto Trueplay was restored to its initial enabled setting afterwards.

The optional Probe Auto Trueplay.bat reads initial local events and writes only the calibration and microphone fields to probe_trueplay.json. It creates short-lived subscriptions and removes them afterwards. Run it from Windows with the speaker IP when checking events. A successful subscription with no received event is inconclusive.

## Sources

- https://docs.sonos.com/llms.txt
- https://docs.sonos.com/docs/authorize
- https://sonos.svrooij.io/services/device-properties
- https://github.com/nickblt/sonos-websocket
- https://support.sonos.com/en-us/article/automatic-trueplay-tm
