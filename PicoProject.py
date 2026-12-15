from machine import Pin, PWM, Timer
from RFID_SENSOR_REAL import MFRC522
import time
import struct #Coverts bewteen Python values and binary data

Buzzer1Pin = 6
Buzzer2Pin = 8
Buzzer3Pin = 10
ObstacleAvoidPin = 28

Buzzers = (PWM(Pin(Buzzer1Pin)), PWM(Pin(Buzzer2Pin)), PWM(Pin(Buzzer3Pin)))
ObstacleAvoid = Pin(ObstacleAvoidPin, Pin.IN)
BuzzerState = [[0,0],[0,0],[0,0]] #Time, Duty

TIMER_PERIOD = 5 #milliseconds
RAMP_DOWN = False #A variable for gradually ramping down the buzzers. Hopefully it will make the sound quality better.
FADE_PERCENTAGE = 0.85
FADE_CUTOFF = 200

song_file = None
next_note = None
Songs = { # RFID = Disk. Each Disk holds 2 songs based on Obstacle Avoidance Module
    "8853d6df" : ("Mary Had a Little Lamb_table.bin", "Jingle bells_table.bin"),
    "88538be5" : ("Beethoven - Fur Elise.mid_table.bin", "Twinkle Twinkle Little Star (MIDI Version)_table.bin"),
         }

def update_buzzers(timer): #Pico timer automatically passes 1 argument so this is needed.
    for i in range(0,len(Buzzers)):
        if BuzzerState[i][0] > 0: #If time left on the tone is greater than 0, then tick down
            BuzzerState[i][0] -= TIMER_PERIOD
        elif BuzzerState[i][1] > 0: #If the time left on the tone is over, start fading out
            if RAMP_DOWN == True:
                BuzzerState[i][1] = int(BuzzerState[i][1] * FADE_PERCENTAGE)
                if BuzzerState[i][1] < FADE_CUTOFF:
                    BuzzerState[i][1] = 0
            else:
                BuzzerState[i][1] = 0
            Buzzers[i].duty_u16(BuzzerState[i][1])

def play_tone(buzzerNumber, frequency, duration):
    if frequency < 8:
        return
    
    if frequency <= 400:
        duty = 32768
    else:
        duty = max(400, int(32768 * (400 / frequency) ** 2)) ##Clamping the dutying trying to minimize loud high notes
    
    Buzzer = Buzzers[buzzerNumber]
    BuzzerState[buzzerNumber][0] = duration
    BuzzerState[buzzerNumber][1] = duty
    
    Buzzer.freq(int(frequency))
    Buzzer.duty_u16(duty)
        
def stop_buzzers():
    for i in range(0,len(Buzzers)):
        BuzzerState[i][0] = 0
        BuzzerState[i][1] = 0
        Buzzers[i].duty_u16(0)
        
def end_song():
    global song_file, next_note
    stop_buzzers()
    next_note = None
    if song_file is not None:
        song_file.close()
        song_file = None

#RFID Reader
reader = MFRC522(sck=18, mosi=19, miso=16, rst=20, cs=17)

version = reader._rreg(0x37)
print("Reader check:", hex(version))
if version in (0x00, 0xFF):
    print("Reader not responding. Check wiring and solder joints.")
else:
    print("Reader OK. Hold a tag over the module.")
  
miss_count = 0
MISS_LIMIT = 2
RFID_POLL_MS = 100

known = {}
last = None

# Main loop
Timer().init(period=TIMER_PERIOD, mode=Timer.PERIODIC, callback=update_buzzers) # Built in PICO timer that will update buzzers on a loop
next_note_ms = 0
last_rfid_ms = time.ticks_ms()

while True:
    now = time.ticks_ms() #Pico's built millisecond counter, essentially grabs current
    
    # Plays the music from the .bin file
    while song_file is not None:
        if next_note is None:
            chunk = song_file.read(7) #Reads the files 7 bytes at a time, because 7 byte is the length of 1 set of tones for the buzzers
            if len(chunk) < 7: # No more notes left to read
                song_file.close()
                song_file = None
                break
            next_note = struct.unpack("<BHHH", chunk) #Unpacks the bytes into Python: buzzer_id, wait_ms, duration_ms, freq_hz
            # < = the least significant byte is stored first. Matching how the Raspberry Pi Pico's processor reads memory
            # B = 1 byte int, H = 2 byte int
            next_note_ms = time.ticks_add(next_note_ms, next_note[1])
        
        if time.ticks_diff(now, next_note_ms) < 0: # Checks if next_note_ms is still in the future, and exits the loop early if it is not time to play the note yet.
            break

        buzzer_id, wait_ms, duration_ms, freq_hz = next_note
        next_note = None
        play_tone(buzzer_id, freq_hz, duration_ms)
    
    # Poll RFID every 100 ms
    if time.ticks_diff(now, last_rfid_ms) >= RFID_POLL_MS:
        last_rfid_ms = now
        reader.init()
        stat, _ = reader.request(reader.REQIDL)
        
        if stat == reader.OK:
            stat, uid = reader.anticoll()
            if stat == reader.OK:
                miss_count = 0
                tag_id = "".join("%02x" % x for x in uid[:4])
                
                ObstacleAvoidValue = ObstacleAvoid.value() #1 if clear, 0 if obstacle
                if tag_id in Songs:
                    SongId = Songs[tag_id][ObstacleAvoidValue]
                else:
                    SongId = tag_id # For first time calibration, it gets tag_id instead of songId
                
                if SongId == last:
                    continue
                
                if tag_id not in known:
                    known[tag_id] = len(known) + 1
                    print("NEW tag #%d  UID: %s" % (known[tag_id], tag_id))
                else:
                    print("Seen before: tag #%d  UID: %s" % (known[tag_id], tag_id))
                    
                last = SongId
                end_song()
                if tag_id in Songs:
                    # Songs are saved as .bin for maximum storage.
                    song_file = open(SongId, "rb") #Opens the song.bin
                    next_note_ms = now
                    print(SongId)
                continue
            
        # No tag in range
        miss_count += 1
        if miss_count >= MISS_LIMIT:
            miss_count = 0
            last = None
            end_song()