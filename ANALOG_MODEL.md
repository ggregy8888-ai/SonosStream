# How the analog presets relate to the physical media

Sonos Stream Fixed starts with decoded PCM from Windows or a WAV file. The analog presets model selected audible properties of vinyl, cassette and open-reel playback. Their settings describe a listening profile for each medium and condition. The numbers below are the app's coefficients and signal measurements. Real copies also depend on mastering, transport, alignment, condition and playback equipment.

## Live signal controls and measurement

The original six profiles are detailed below. Seven more profiles use the following settings. Frequencies are nominal filter cutoffs and the noise targets describe the generators before the user controls.

| Profile | High-pass (Hz) | Low-pass (Hz) | Wow (%) | Noise target (dBFS) |
| --- | ---: | ---: | ---: | ---: |
| Vinyl Audiophile | 18 | 19300 | 0.035 | -77 |
| Vinyl Warm | 21 | 16000 | 0.11 | -66 |
| Vinyl Vintage | 35 | 12500 | 0.30 | -55 |
| Cassette Metal Type IV | 23 | 18400 | 0.065 | -69 |
| Cassette Studio | 24 | 16800 | 0.045 | -66 |
| Cassette Walkman | 55 | 11500 | 0.33 | -51 |
| Reel-to-Reel | 19 | 19500 | 0.027 | -72 |
| Lo-Fi: Focus | 60 | 2000 | 0.24 | -66 |

Reel-to-Reel uses an arctangent saturation curve, no treble pre-emphasis and a broad 1.6 dB lift at 48 Hz. The live controls interpolate changes across a block. Saturation blends the shaped signal with a delayed linear path. The effect mix aligns the dry signal to the oversampling filter and uses a shared transport delay. Motion scales with the mix. Width and output gain follow that mix.

The live meter observes the output of the DSP before PCM conversion and encoding. It estimates intersample peaks with the example four-phase FIR filter from [ITU-R BS.1770-5, Annex 2](https://www.itu.int/dms_pubrec/itu-r/rec/bs/R-REC-BS.1770-5-202311-I%21%21PDF-E.pdf), retaining eleven prior samples per channel across blocks. The display holds the greater of the interpolated and sample peaks. Sample protection operates separately. No loudness normalization or true-peak limiting is implied.

## Why the bass differs

### Stereo vinyl groove and RIAA equalization

A stereo LP has two groove walls at 45 degrees. Lateral stylus motion represents the channel sum, and vertical motion represents the channel difference. Strong low-frequency difference information can demand large vertical excursions. Some cuts use an elliptical equalizer to narrow stereo bass and retain more of the center signal. The crossover is a mastering choice. [Groove geometry and cutting limits](https://symposium.music.org/index.php?id=7733&option=com_content&view=article) [Mastering practice](https://makingvinyl.com/mastering-for-vinyl-tips-for-digital-mastering-engineers/)

Sonos Stream Fixed first applies a fourth-order high-pass filter to both channels. It then computes `Mid = (L + R) / 2` and `Side = (L - R) / 2`, applies a second-order Butterworth high-pass filter to Side, and reconstructs `L = Mid + Side` and `R = Mid - Side`. Before the later effects, the Mid response is the common high-pass response, and the Side response is the product of the common and Side high-pass responses. A centered kick drum at 50 Hz goes through the first filter and skips the Side filter. A wide 50 Hz bass part loses much of its left-right difference. The Side cutoff denotes a gradual transition into narrower bass.

RIAA is a complementary recording and replay EQ. Cutting reduces bass and raises treble. The phono stage applies the inverse curve to restore the intended tonal balance. Its three main time constants are 3180, 318 and 75 microseconds, corresponding to approximately 50, 500 and 2122 Hz. The ideal replay transfer is `H(s) = K (1 + 0.000318 s) / ((1 + 0.003180 s) (1 + 0.000075 s))`, with gain `K` chosen for unity at 1 kHz. The complementary recording curve is its reciprocal. Both channels receive this EQ. The elliptical EQ operates on the channel difference. The app receives line-level digital audio. Its program EQ uses the filters in the table below, and the low-mid pop shape is inspired by a phono transient. [Stanley Lipshitz, On RIAA Equalization Networks](https://aes.org/publications/elibrary/elibrary-page/?id=3197) [RIAA recording and replay curves](https://stereophile.com/content/cut-and-thrust-riaa-lp-equalization)

### Cassette tape and playback head

A compact cassette runs at about 4.76 cm/s. A longer recorded wavelength corresponds to a lower frequency at a fixed tape speed. The playback head's geometry can create a low-frequency response irregularity, often called a head bump. Its position and size depend on the head and tape speed. The app represents that behavior with an identical peaking filter in each channel after a third-order input high-pass filter. These stages produce a low-frequency rise above a separate sub-bass roll-off and preserve the original stereo relationship. [Magnetic Recording, head-bump response](https://www.worldradiohistory.com/BOOKSHELF-ARH/Technology/Technology-Radio/Magnetic-Recording-Lowman-1972.pdf#page=95)

Actual cassette replay equalization commonly pairs a 3180-microsecond low-frequency time constant with 120 microseconds for Type I or 70 microseconds for Type II and IV. These are replay settings tied to tape type and recording practice. The app uses a different, paired high shelf around its saturation stage to give treble a different drive level. The shelves, head bump and output cutoff together define the app's cassette tone. [IASA replay equalization table](https://www.iasa-web.org/book/export/html/3388)

### CD and the digital reference

CD audio stores two 16-bit PCM channels sampled at 44.1 kHz. Center and stereo bass are represented as samples, with no groove excursion or tape head in the signal's storage path. A CD release can still have its own mastering EQ. The format also allows optional 50/15-microsecond emphasis to be compensated on replay. [IEC 60908](https://webstore.iec.ch/en/publication/3885) [SBE Compact Disk Recording and Reproduction](https://sbe.org/handbook/fundamentals/Audio/Audio-Compact_Disk.pdf#page=1)

**Clean Protected** (preset "none") bypasses the analog effects but retains the soft-knee limiter above about -1 dBFS. **Pure Digital** (live preset "pure") also bypasses this limiter, the clock interpolator and FLAC dither. WAV and FLAC still convert to their output bit depths. MP3 remains lossy. See README-FIXED.md for the limits of this reference.

### Calculated bass response at 48 kHz

These values come from the filters in [analog_presets.py](analog_presets.py). The two gain columns report only the input high-pass stage. The last column reports either the additional Side attenuation or the peak of the separate cassette EQ stage. Saturation, changing delay and noise also affect the processed signal.

| Preset | Input high-pass | Gain at 20 Hz | Gain at 50 Hz | Additional bass treatment |
| --- | --- | ---: | ---: | --- |
| Vinyl Mint | 22 Hz, fourth order | -4.97 dB | -0.01 dB | 120 Hz Side high-pass, -15.34 dB in Side at 50 Hz |
| Vinyl Classic | 28 Hz, fourth order | -11.97 dB | -0.04 dB | 140 Hz Side high-pass, -17.96 dB in Side at 50 Hz |
| Vinyl Worn & Warped | 45 Hz, fourth order | -28.18 dB | -1.55 dB | 180 Hz Side high-pass, -22.28 dB in Side at 50 Hz |
| Cassette Fresh Type II | 30 Hz, third order | -10.93 dB | -0.20 dB | +2.0 dB peaking EQ at 55 Hz, Q 1.5 |
| Cassette Lightly Worn Type I | 40 Hz, third order | -18.13 dB | -1.01 dB | +3.5 dB peaking EQ at 65 Hz, Q 1.4 |
| Cassette Worn Lo-Fi | 75 Hz, third order | -34.44 dB | -10.93 dB | +3.0 dB peaking EQ at 95 Hz, Q 2.2 |

## Vinyl color, groove defects and speed

| Preset | Output low-pass | Additional shelf | Saturation drive and bias | Wow setting | Pink noise and crackle targets | Dust clicks and pops per second |
| --- | --- | --- | --- | --- | --- | --- |
| Mint LP | 17.5 kHz, second order | | 1.25, 0.03 | 0.08% | -68 and -59 dBFS | 0.65 and 0.12 |
| Classic | 14.5 kHz, second order | -1.5 dB at 9 kHz | 1.75, 0.06 | 0.18% | -60 and -50.5 dBFS | 1.90 and 0.45 |
| Worn & Warped | 11 kHz, third order | -2.5 dB at 6 kHz | 2.30, 0.10 | 0.38% | -52 and -43.5 dBFS | 4.20 and 1.10, plus the cyclic scratch |

- **Saturation.** The app uses a biased `tanh(drive * (x + bias)) - tanh(drive * bias)` at 4x oversampling, with a first-order 5 Hz DC blocker. The bias gives the two half-cycles different curvature. This is a general nonlinear coloration model. Groove tracing and cartridge behavior in a real system depend on the stylus, cut and alignment. [Ortofon on groove and stylus geometry](https://ortofon.com/pages/what-is-mono)
- **Inner groove.** At constant RPM the groove passes more slowly under the stylus near the center, leaving less distance per period for high frequencies. Worn & Warped adds a constant simulation of this character. It takes a 4 kHz high-pass branch, applies separate nonlinear shaping, and mixes the branch back at 35% before RMS compensation. The model uses a fixed branch weight throughout the track. [Inner groove speed and tracing distortion](https://symposium.music.org/index.php?id=7733&option=com_content&view=article)
- **Surface noise and scratches.** [The artifact generator](analog_artifacts.py) convolves random click and pop impulses with shaped bipolar pulses. It uses Poisson event counts and bounded, power-shaped amplitudes. The 15% crossfeed is applied to the generated defects. Pink noise is added separately. In Worn & Warped, the same panned scratch recurs once every 1.800 s, the period of one rotation at 33 1/3 RPM, with jitter of up to 12 samples.
- **Wow.** A fractional delay with four-point Catmull-Rom interpolation varies the time at which samples are read. Vinyl combines a 0.555 Hz oscillator with filtered random drift. The listed percentages are settings for this synthetic modulation, and the relative pitch variation follows the rate of change of the delay.

For vinyl the signal order is input high-pass, Mid/Side EQ, crackle mix, saturation, pink noise mix, low-pass and optional shelf, then wow. The dBFS noise figures are generator targets. Filtering, saturation and the number of events in the test window affect the combined level at the output.

## Cassette saturation, tape hiss and transport

| Preset | Output low-pass | Pre-emphasis during saturation | Saturation drive | Wow and flutter settings | Azimuth delay amplitude | Hiss target | Dropout wear control |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Fresh Type II | 15.5 kHz, second order | +2 dB at 4.5 kHz | 1.45 | 0.10% and 0.03% | 0.05 ms | -62 dBFS | 0.00 |
| Lightly Worn Type I | 13 kHz, third order | +3 dB at 4.0 kHz | 2.00 | 0.24% and 0.08% | 0.12 ms | -54 dBFS | 0.15 |
| Worn Lo-Fi | 8.5 kHz, fourth order | +4 dB at 3.2 kHz | 2.70 | 0.45% and 0.16% | 0.22 ms | -46 dBFS | 0.65 |

- **Magnetic saturation.** Real tape and a deck's bias and replay settings produce level-dependent coloration. The preset applies a treble shelf before a symmetric 4x-oversampled waveshaper, then an inverse shelf. The waveshaper blends a normalized tanh curve with a cubic term. Its curve is static and the chain uses RMS compensation. The model parameters specify the sound of the preset. The standards use separate tape replay curves. [IASA on playback EQ](https://www.iasa-web.org/book/export/html/3388) [IASA on tape replay and noise reduction](https://www.iasa-web.org/tc04/magnetic-tapes-noise-reduction)
- **Hiss.** Pink-shaped noise is band-limited to about 1 to 12 kHz and mixed after the program low-pass and time modulation. This lets a dark Lo-Fi program retain a brighter hiss. Dolby noise reduction on a real recording is a separate encode/decode system. [IASA noise reduction guidance](https://www.iasa-web.org/tc04/magnetic-tapes-noise-reduction)
- **Transport and azimuth.** Cassette wow uses 1.25 Hz plus slow random drift. Flutter uses a 7.2 Hz oscillator plus random modulation filtered to 6.0 to 8.5 Hz. The azimuth effect is opposing L/R delays at 0.25 Hz, with the listed peak interchannel skew. In real playback an angle mismatch also causes wavelength-dependent cancellation across the track. The preset captures the changing stereo timing with a simple delay model. [Canadian Conservation Institute on azimuth](https://www.canada.ca/en/conservation-institute/services/conservation-preservation-publications/technical-bulletins/digitization-audio-tapes.html)
- **Intermittent tape contact.** The physical Wallace spacing law gives an amplitude loss of `54.6 * d / wavelength` dB, where `d` is head-to-tape spacing. At fixed tape speed the loss increases with frequency. The app approximates the resulting dips with a 12 ms attack, 55 ms release, and up to 8 ms of channel skew. The event envelope `e` mixes the original with a 1.5 kHz low-pass version and applies gain `1 - e * (1 - 10^(-6/20))`. That gain reaches -6 dB at full envelope depth. The actual depth depends on wear, and the top end can dip further through the filter blend. [Wallace, The Reproduction of Magnetically Recorded Signals](https://onlinelibrary.wiley.com/doi/abs/10.1002/j.1538-7305.1951.tb03699.x)

For cassette the signal order is input high-pass, head bump, saturation between the paired shelves, dropouts, program low-pass, wow/flutter/azimuth, then hiss. Dropouts are bypassed at zero wear. For positive wear the event rate is `0.15 + 1.85 * wear^1.3` per second, about 0.31 for Type I and 1.21 for Lo-Fi. The presets combine selected tape characteristics and playback wear. Repeated analog copying would require recording and replaying through successive generations.

## Level match with clean sound

Each analog preset ends its processed branch with one fixed gain, `makeup_db` in [analog_presets.py](analog_presets.py), between -0.48 dB (Cassette Walkman) and +0.45 dB (Vinyl: Worn & Warped LP), except +6.9 dB for Lo-Fi: Focus, whose hit softening turns the programme down. The gains were set so that, at default controls, each preset averages, within about 0.35 dB, the K-weighted integrated loudness (ITU-R BS.1770 with gating) of the unprocessed signal over synthetic music-like material at -23, -18 and -12 LUFS. The gain is applied before the effect mix, so 0% remains the dry signal at its own level, and Output trim still works on top. It does not follow the programme. One constant cannot cancel what a preset's filters do to a particular spectrum: single items can differ by more than 1 dB, mainly with the darker and bass-cutting presets. Dry and processed signals also differ in phase, so intermediate mix settings can be quieter than either end, most of all on bass-heavy material.

## Hit softening in Lo-Fi: Focus

Lo-Fi: Focus uses the vinyl chain with a third-order 2 kHz low-pass, followed by a stereo-linked gain stage. It compares the short-term level with a 2.5 s average of the same programme and removes 85% of whatever rises above a point 6 dB below that average, by at most 14 dB, with a 60 ms release. Because the reference is the programme itself, the effect does not depend on the source volume. A sudden loud section starts quieter and settles over a few seconds.

## Noise in silence

Vinyl, tape and reel presets keep their hiss, surface noise and crackle running while the source is silent, for as long as playback lasts. "Mute noise and crackle in silence" is their optional alternative and the factory setting of Lo-Fi: Focus only. When it is on, the gate watches the captured input and treats peaks above -100 dBFS as sound, so quiet passages and fade-outs keep their noise bed. After 0.5 s without sound it fades the hiss, surface noise and crackle out over 60 ms. Rests shorter than that leave the noise in place. When sound returns, the noise fades back in within one processing block. The music itself is not gated. The offline WAV processor does not use this setting.

## Interpreting the settings

By default all analog profiles use RMS compensation after saturation, with a gain ceiling of +6 dB. The WAV processor measures RMS across the input clip. The streaming processor normally adapts its gain over roughly 50 ms, carries filter and delay state across blocks, and crossfades over 10 ms when switching presets. The seeded artifact generators follow the same setting ranges in both modes, with different random event sequences.

An LP cutoff or tape boost describes a filter stage. A noise target describes a generator. A wow or wear value controls an effect. These are individually testable model parameters. Physical records and tapes vary across pressings, formulations, decks and storage conditions. A measured capture of a particular copy and playback setup would be the reference for matching that hardware.
