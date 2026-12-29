# Public roadmap

These are proposed milestones, **not promises or deployment schedules**. Detailed device logs and private investigation notes are deliberately excluded.

## Current — v0.2.2 experimental monitor preview

- [x] Combined read-only Home Assistant add-on source and pinned ebusd build
- [x] Fix passive startup with a pinned local BAI decoder and mock enhanced adapter CI validation
- [x] Eight-tab WebUI: local simulation plus Ingress backend
- [x] Typed diagnostic cache snapshots with explicit quality / unknown freshness
- [x] Bounded MQTT status debugging and allowlisted read-only terminal
- [x] Offline simulation download, Docker mock-Supervisor integration smoke test
- [x] Public privacy/secret scanning and curated release process
- [x] Monitor data quality, schema-1 compatibility projection and schema-2 preview
- [x] Default-off supervised native byte-log source candidate and bounded administrator archive
- [ ] Validate actual HA authorization, native raw capture/rotation and error conditions before wider use
- [ ] Hard disk quota and loss-accounted recording before unattended capture
- [ ] Validate the 0.2.2 image build and HA publisher/consumer migration without enabling the bus

## Next — installation and quality

- [x] Basic Ingress / Supervisor startup checked on a Home Assistant installation with **bus disabled**
- [ ] Validate the inherited 0.2.1 passive ebusd startup on Home Assistant with a real adapter (no active writes)
- [ ] Validate MQTT topic compatibility with an existing ebusd installation
- [ ] Confirm passive BAI profile decoding, actual device compatibility and source timestamps where possible
- [ ] Review accessibility, keyboard navigation, mobile layouts and failure-state UX
- [ ] Add reproducible example datasets, never actual user captures

## Planned — history and comparison

- [ ] Opt-in historical data import or Home Assistant Recorder integration
- [ ] Compare measured and simulated heating cycles
- [ ] Optional thermal parameter calibration against documented historical samples
- [ ] Export with privacy safeguards and explicit user consent

## Long-term research, not active control

- [ ] Evaluate control strategies offline and document failure modes
- [ ] Separate, explicitly approved architecture and safety review **before** any proposal to control a physical boiler
- [ ] Additional device models only after independent, documented compatibility tests

No heating control, pump override, SetMode or unrestricted shell is committed by this roadmap.
