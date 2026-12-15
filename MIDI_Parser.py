import os
import struct
import tkinter as tk
from tkinter import filedialog
import mido

# Output limit for the saved .txt and .bin files: a number (e.g., 500) or None for ALL rows
MAX_ROWS = None

# How many rows to print in the Thonny Shell: a number (e.g., 20) or None for ALL rows
PRINT_ROWS = 10

# Short gap (ms) inserted between back-to-back identical notes on the same buzzer (0 to disable)
RETRIGGER_GAP_MS = 15

# Binary row layout: little-endian, no padding (7 bytes per row)
# B = buzzer_id (1 byte), H = wait_ms (2 bytes), H = duration_ms (2 bytes), H = frequency_hz (2 bytes)
ROW_FORMAT = "<BHHH"


def midi_note_to_hz(note):
  freq = round(440.0 * (2.0 ** ((note - 69) / 12.0)))
  return max(8, freq)  # RP2040 hardware PWM requires frequency >= 8 Hz


def pick_midi_file():
  root = tk.Tk()
  root.withdraw()
  root.attributes("-topmost", True)
  path = filedialog.askopenfilename(
      title="Select a MIDI file",
      filetypes=[("MIDI files", "*.mid *.midi"), ("All files", "*.*")],
  )
  root.destroy()
  return path


def parse_midi_to_table(
    midi_path,
    txt_path,
    bin_path,
    max_rows=None,
    trim_leading_silence=True,
    retrigger_gap_ms=RETRIGGER_GAP_MS,
):
  mid = mido.MidiFile(midi_path)

  active_counts = {}  # (channel, note) -> [active_count, latest_order]
  slots = [None, None, None]  # Active (note, start_ms) per buzzer (0, 1, 2)
  completed_notes = []  # (start_ms, buzzer_id, duration_ms, freq_hz)

  current_ms = 0.0
  order = 0
  batch_dirty = False
  batch_note_on = set()
  batch_note_off = set()

  def flush_batch(now_ms):
    nonlocal batch_dirty
    if not batch_dirty:
      return

    # Deduplicate identical pitches across channels, keeping the newest trigger
    unique_pitches = {}
    for (_, note), (count, note_order) in active_counts.items():
      if count > 0:
        if note not in unique_pitches or note_order > unique_pitches[note]:
          unique_pitches[note] = note_order

    # Cap at 3 voices: lowest (bass), highest (melody), and newest middle note
    if len(unique_pitches) <= 3:
      target = set(unique_pitches.keys())
    else:
      sorted_pitches = sorted(unique_pitches.keys())
      low = sorted_pitches[0]
      high = sorted_pitches[-1]
      mid_note = max(sorted_pitches[1:-1], key=lambda p: unique_pitches[p])
      target = {low, mid_note, high}

    # Pitches that received both note_off and note_on at the exact same timestamp
    retriggered = batch_note_on & batch_note_off

    # Finalize notes on buzzers whose pitches ended, were displaced, or re-triggered
    for buzzer_id in range(3):
      if slots[buzzer_id] is not None:
        slot_note, start_ms = slots[buzzer_id]
        if slot_note not in target or slot_note in retriggered:
          duration_ms = now_ms - start_ms
          if duration_ms > 0:
            completed_notes.append(
                (start_ms, buzzer_id, duration_ms, midi_note_to_hz(slot_note))
            )
          slots[buzzer_id] = None

    # Assign new notes to free buzzers without interrupting held notes
    playing = {slot[0] for slot in slots if slot is not None}
    for note in sorted(target):
      if note not in playing:
        free_buzzer = slots.index(None)
        slots[free_buzzer] = (note, now_ms)

    batch_dirty = False
    batch_note_on.clear()
    batch_note_off.clear()

  for msg in mid:
    # Flush all simultaneous events from the previous timestamp before advancing time
    if msg.time > 0:
      flush_batch(round(current_ms))
      current_ms += msg.time * 1000.0

    # Skip metadata, SysEx, and MIDI percussion (channel 9 in 0-based indexing)
    if msg.is_meta or not hasattr(msg, "channel") or msg.channel == 9:
      continue

    if msg.type == "note_on" and msg.velocity > 0:
      order += 1
      key = (msg.channel, msg.note)
      if key in active_counts:
        active_counts[key][0] += 1
        active_counts[key][1] = order
      else:
        active_counts[key] = [1, order]
      batch_note_on.add(msg.note)
      batch_dirty = True
    elif msg.type == "note_off" or (msg.type == "note_on" and msg.velocity == 0):
      key = (msg.channel, msg.note)
      if key in active_counts:
        active_counts[key][0] -= 1
        if active_counts[key][0] <= 0:
          del active_counts[key]
      batch_note_off.add(msg.note)
      batch_dirty = True

  # Flush the final timestamp batch and close any notes still held at EOF
  end_ms = round(current_ms)
  flush_batch(end_ms)
  for buzzer_id in range(3):
    if slots[buzzer_id] is not None:
      slot_note, start_ms = slots[buzzer_id]
      duration_ms = end_ms - start_ms
      if duration_ms > 0:
        completed_notes.append(
            (start_ms, buzzer_id, duration_ms, midi_note_to_hz(slot_note))
        )
      slots[buzzer_id] = None

  # Sort notes chronologically by start time, then buzzer_id
  completed_notes.sort(key=lambda item: (item[0], item[1]))

  # Optionally carve a tiny gap between back-to-back identical notes on the same buzzer
  if retrigger_gap_ms > 0:
    last_idx_for_buzzer = [None, None, None]
    for idx, (start_ms, b_id, dur_ms, freq_hz) in enumerate(completed_notes):
      prev_idx = last_idx_for_buzzer[b_id]
      if prev_idx is not None:
        p_start, p_bid, p_dur, p_freq = completed_notes[prev_idx]
        gap = min(retrigger_gap_ms, p_dur // 3)
        if p_freq == freq_hz and gap > 0 and (p_start + p_dur) > (start_ms - gap):
          new_dur = max(1, start_ms - p_start - gap)
          completed_notes[prev_idx] = (p_start, p_bid, new_dur, p_freq)
      last_idx_for_buzzer[b_id] = idx

  # Build final table as (buzzer_id, wait_ms, duration_ms, frequency_hz)
  table = []
  if completed_notes:
    last_start_ms = completed_notes[0][0] if trim_leading_silence else 0
    for start_ms, buzzer_id, duration_ms, freq_hz in completed_notes:
      wait_ms = max(0, start_ms - last_start_ms)
      last_start_ms = start_ms
      table.append((buzzer_id, wait_ms, duration_ms, freq_hz))

  total_rows = len(table)

  if max_rows is not None:
    table = table[:max_rows]

  # 1. Write human-readable .txt file
  with open(txt_path, "w", encoding="utf-8") as f:
    f.write("# (buzzer_id, wait_ms, duration_ms, frequency_hz)\n")
    f.write("MUSIC_TABLE = (\n")
    for buzzer_id, wait_ms, duration_ms, freq_hz in table:
      f.write(
          f"    ({buzzer_id}, {wait_ms:5d}, {duration_ms:5d}, {freq_hz:5d}),\n"
      )
    f.write(")\n")

  # 2. Write compact .bin file (7 bytes per row, 16-bit unsigned max = 65535)
  clamped_rows = 0
  with open(bin_path, "wb") as bf:
    for buzzer_id, wait_ms, duration_ms, freq_hz in table:
      if wait_ms > 65535 or duration_ms > 65535 or freq_hz > 65535:
        clamped_rows += 1
      bf.write(
          struct.pack(
              ROW_FORMAT,
              buzzer_id,
              min(65535, wait_ms),
              min(65535, duration_ms),
              min(65535, freq_hz),
          )
      )

  return table, total_rows, clamped_rows


def main():
  midi_path = pick_midi_file()
  if not midi_path:
    print("No MIDI file selected.")
    return

  folder = os.path.dirname(midi_path)
  base_name = os.path.splitext(os.path.basename(midi_path))[0]
  txt_path = os.path.join(folder, f"{base_name}_table.txt")
  bin_path = os.path.join(folder, f"{base_name}_table.bin")

  table, total_rows, clamped_rows = parse_midi_to_table(
      midi_path, txt_path, bin_path, max_rows=MAX_ROWS
  )
  bin_bytes = len(table) * struct.calcsize(ROW_FORMAT)

  print(f"Done! Wrote {len(table)} of {total_rows} total rows.")
  print("TXT:", txt_path)
  print(f"BIN: {bin_path} ({bin_bytes} bytes)")
  if clamped_rows > 0:
    print(f"Warning: {clamped_rows} row(s) had wait_ms/duration_ms > 65535 and were clamped in .bin.")

  rows_to_print = table if PRINT_ROWS is None else table[:PRINT_ROWS]
  print(f"\nShowing {len(rows_to_print)} of {len(table)} rows:")
  print("# (buzzer_id, wait_ms, duration_ms, frequency_hz)")
  print("MUSIC_TABLE = (")
  for buzzer_id, wait_ms, duration_ms, freq_hz in rows_to_print:
    print(f"    ({buzzer_id}, {wait_ms:5d}, {duration_ms:5d}, {freq_hz:5d}),")
  print(")")


if __name__ == "__main__":
  main()