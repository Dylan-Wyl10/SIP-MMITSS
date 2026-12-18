# BSM Map Viewer

Plot vehicle paths from SAE J2735 Basic Safety Messages (BSMs) on an interactive map.

You need Python 3.8 or newer and an internet connection to view the map. No extra Python packages are required.

## Try the example

If you already have this repository, open a terminal in `MRP1211_2025Sep/bsm-map-viewer` and skip the first two commands.

```bash
git clone https://github.com/Dylan-Wyl10/SIP-MMITSS.git
cd SIP-MMITSS/MRP1211_2025Sep/bsm-map-viewer
python3 -m bsm_map examples/synthetic_warren_northbound.txt
```

Open **bsm_map.html** in your browser. A circle marks the start and a square marks the end. Click a dot to see position, speed, heading, and time when available.

## Map your own drive

From the same folder, choose the command for your file and replace the sample filename with its path.

**PCAP or PCAPNG capture**

```bash
python3 -m bsm_map drive.pcap -o drive.html
```

**TXT file** with one complete BSM hex message per line, starting with `0014`

```bash
python3 -m bsm_map drive.txt -o drive.html
```

Either command creates **drive.html**. Open it in your browser. Keep the output filename different from the input filename.

You can also use a CSV file with a BSM hex column.

To compare drives, list both files in one command.

```bash
python3 -m bsm_map drive1.pcap drive2.pcap -o comparison.html
```

For more options, run `python3 -m bsm_map --help`.
