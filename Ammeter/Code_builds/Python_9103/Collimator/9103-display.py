
import serial
import socket
import json
import time
import pygame
from collections import deque
import os
import signal
import re
os.environ["SDL_VIDEODRIVER"] = "kmsdrm"

# USB serial device
# Run: ls -l /dev/serial/by-id/
SERIAL_PORT = "/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_AG0L3I63-if00-port0"


BAUDRATE = 57600
# 9103 configuration
AUTO_RANGE = True
FILTER_SETTING = 32       # F032
INPUT_MODE = 0             # G0
BIAS_MODE = 0              # B0
# Sampling
# "standard" = uppercase I, known to work on python 9103
# "high"     = lowercase i, original RBD high-speed mode, not working
SAMPLE_MODE = "standard"
SAMPLE_RATE = 100          # I0100 or i0100
# Software averaging
AVERAGE_SAMPLES = 8        # Rolling average; 1 disables averaging
EMA_ALPHA = 1.0            # 1.0 disables exponential smoothing
current_range_val = 20.0
current_range_unit = "uA"
current_range_nA = 20000.0
is_overrange = False
UNIT_MULTIPLIERS = {
    'A': 1e9,
    'mA': 1e6,
    'uA': 1e3,
    'nA': 1.0,
    'pA': 1e-3
}
# Display
SCREEN_WIDTH = 1480
SCREEN_HEIGHT = 320
FPS = 60
DISPLAY_RANGE_NA = 20000   # Bar graph full scale
DISPLAY_DECIMALS = 2
# Network
UDP_IP = "192.168.42.15"
UDP_PORT = 60002
UDP_CHANNEL = "ch_col1_ival"
UDP_INTERVAL = 1.0         # Seconds between UDP packets
# Terminal output
PRINT_INTERVAL = 5.0      # Seconds between terminal updates

current_nA = 0.0
raw_nA = 0.0
ema_nA = 0.0

samples = deque(maxlen=AVERAGE_SAMPLES)

last_udp_time = 0
last_print_time = 0

BLACK = (0, 0, 0)
WHITE = (255, 255, 255)
GRAY = (100, 100, 100)
CYAN = (0, 255, 255)
GREEN = (0, 255, 0)
RED = (255, 50, 50)
BLUE = (50, 120, 255)
YELLOW = (255, 255, 60)


port = serial.Serial(
    SERIAL_PORT,
    baudrate=BAUDRATE,
    bytesize=serial.EIGHTBITS,
    parity=serial.PARITY_NONE,
    stopbits=serial.STOPBITS_ONE,
    timeout=0
)


def send_command(command):
    port.write(bytes('&' + command + '\n', 'utf-8'))

# 9103 init
print("Initializing 9103...")

if AUTO_RANGE:
    send_command('R0')
    time.sleep(0.1)
send_command(f'F{FILTER_SETTING:03d}')
time.sleep(0.1)
send_command(f'G{INPUT_MODE}')
time.sleep(0.1)
send_command(f'B{BIAS_MODE}')
time.sleep(0.1)

if SAMPLE_MODE == "high":
    SAMPLE_COMMAND = f'i{SAMPLE_RATE:04d}'
    STOP_COMMAND = 'i0000'
else:
    SAMPLE_COMMAND = f'I{SAMPLE_RATE:04d}'
    STOP_COMMAND = 'I0000'

# Start sampling
send_command(SAMPLE_COMMAND)
print(f"Sampling command: {SAMPLE_COMMAND}")

sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
sock.setblocking(False)

def send_udp(value):
    message = {
        UDP_CHANNEL: float(value)
    }
    try:
        sock.sendto(
            json.dumps(message).encode('utf-8'),
            (UDP_IP, UDP_PORT)
        )
    except OSError as e:
        print(f"UDP error: {e}")

def normalize_unit(units):
    return units.strip().replace('µ', 'u').replace('μ', 'u')


def convert_to_nA(value, units):
    units = normalize_unit(units)
    if units not in UNIT_MULTIPLIERS:
        return None
    return value * UNIT_MULTIPLIERS[units]


def convert_from_nA(value_nA, target_unit):
    target_unit = normalize_unit(target_unit)
    if target_unit not in UNIT_MULTIPLIERS:
        return value_nA
    return value_nA / UNIT_MULTIPLIERS[target_unit]

def update_range_from_field(range_field, fallback_unit):
    global current_range_val, current_range_unit, current_range_nA

    match = re.search(r'Range=\s*([0-9.]+)\s*([a-zA-Zµμ]+)', range_field)
    if match:
        r_val = float(match.group(1))
        r_unit = normalize_unit(match.group(2))
        r_nA = convert_to_nA(r_val, r_unit)
        if r_nA is not None and r_nA > 0:
            current_range_val = r_val
            current_range_unit = r_unit
            current_range_nA = r_nA
            return

    # Fallback if Range= is omitted
    unit = normalize_unit(fallback_unit)
    if unit in UNIT_MULTIPLIERS:
        current_range_unit = unit
        default_full_scale = 2.0 if unit in ('mA', 'pA') else 200.0
        current_range_val = default_full_scale
        current_range_nA = convert_to_nA(default_full_scale, unit)


def parse_serial_message(msg):
    global is_overrange

    msg = msg.replace('\x00', '').strip()
    if not msg:
        return []

    # Standard sampling format: &S=,Range=020uA,+10.022,uA
    if msg.startswith('&S='):
        fields = msg.split(',')
        if len(fields) < 4:
            return []
        try:
            is_overrange = '>' in fields[0]
            unit = fields[3]
            update_range_from_field(fields[1], unit)

            value = float(fields[2])
            result = convert_to_nA(value, unit)
            return [result] if result is not None else []
        except ValueError:
            return []

    # High-speed sampling format
    if msg.startswith('&s'):
        fields = msg.strip('&').split(',')
        if len(fields) < 4:
            return []
        is_overrange = '>' in fields[0]
        units = fields[-1]
        update_range_from_field("", units)

        values = fields[2:-1]
        measurements = []
        for value in values:
            try:
                result = convert_to_nA(float(value), units)
                if result is not None:
                    measurements.append(result)
            except ValueError:
                continue
        return measurements

    if 'Failed:' in msg:
        print(f"9103 command error: {msg}")
    return []


def update_measurement(new_values):
    # Update rolling average and optional exponential smoothing.
    global raw_nA, ema_nA, current_nA
    for value in new_values:
        samples.append(value)
    if not samples:
        return
    raw_nA = sum(samples) / len(samples)
    ema_nA = (EMA_ALPHA * raw_nA + (1.0 - EMA_ALPHA) * ema_nA)
    current_nA = ema_nA


pygame.init()
# Physical screen is portrait
screen = pygame.display.set_mode((SCREEN_HEIGHT, SCREEN_WIDTH), pygame.FULLSCREEN)
# Logical canvas is landscape
canvas = pygame.Surface((SCREEN_WIDTH, SCREEN_HEIGHT))

pygame.mouse.set_visible(False)
font_small = pygame.font.SysFont(None, 50)
font_large = pygame.font.SysFont(None, 200)


def draw_bar(current_nA):
    bar_x = 0
    bar_height = 150
    bar_y = SCREEN_HEIGHT - bar_height
    bar_width = SCREEN_WIDTH
    # Background
    pygame.draw.rect(canvas, GRAY, (bar_x, bar_y, bar_width, bar_height))
    # Normalize current to display range (0-2 uA normal, 0-20 uA scaled to 0-10 uA)
    scale_nA = current_range_nA if current_range_nA > 0 else 1.0
    if scale_nA == 20000.0:  # 20 uA range -> 10 uA full scale
        scale_nA = 10000.0
    norm = min(abs(current_nA) / scale_nA, 1.0)

    fill_width = int(norm * bar_width)
    # Colored fill
    pygame.draw.rect(canvas, DYNAMIC_COLOR, (bar_x, bar_y, fill_width, bar_height))
    # Full-height tick marks (quarters)
    for fraction in [0, 1/4, 1/2, 3/4, 1]:
        x = bar_x + int(fraction * bar_width)
        pygame.draw.rect(canvas, WHITE, (x, bar_y, 2, bar_height))
    # Half-height tick marks (eighths)
    for fraction in [1/8, 3/8, 5/8, 7/8]:
        x = bar_x + int(fraction * bar_width)
        pygame.draw.rect(canvas, WHITE, (x, bar_y, 2, bar_height / 2))
    # One-third-height tick marks (sixteenths)
    for fraction in [1/16, 3/16, 5/16, 7/16, 9/16, 11/16, 13/16, 15/16]:
        x = bar_x + int(fraction * bar_width)
        pygame.draw.rect(canvas, WHITE, (x, bar_y, 2, bar_height / 3))
    # Red bar position marker
    if fill_width > 0:
        pygame.draw.rect(canvas, RED, (fill_width - 4, bar_y, 4, bar_height))


def draw_screen(current_nA):
    global DYNAMIC_COLOR

    # Original color selection
    if current_nA < -0.05:
        DYNAMIC_COLOR = BLUE
    elif current_nA >= 0.05:
        DYNAMIC_COLOR = GREEN
    else:
        DYNAMIC_COLOR = CYAN
    canvas.fill(BLACK)
    # Number display, right-aligned like the original
    display_val = convert_from_nA(current_nA, current_range_unit)
    if not is_overrange and abs(current_nA) <= (current_range_nA * 1.05):
        value_text = font_large.render(f"{display_val:+.5f} {current_range_unit}", True, DYNAMIC_COLOR)
    else:
        value_text = font_large.render("OL", True, RED)
    rect = value_text.get_rect()
    rect.topright = (SCREEN_WIDTH - 20, 40)
    canvas.blit(value_text, rect)
    # draw static text:
    value_text = font_small.render("COLL 1: DEFINING", True, CYAN)
    rect = value_text.get_rect()
    rect.topright = (SCREEN_WIDTH - 1150, 20)
    canvas.blit(value_text, rect)
    # Original-style bar graph
    draw_bar(current_nA)
    # Rotate for the portrait-default display
    rotated = pygame.transform.rotate(canvas, 90)
    screen.blit(rotated, (0, 0))
    pygame.display.flip()



print("9103 application started")
print("Press Ctrl+C to stop")
running = True
clock = pygame.time.Clock()
# Buffer for incoming serial lines
serial_buffer = bytearray()
signal.signal(signal.SIGTERM, lambda signum, frame: globals().update(running=False))

try:
    while running:
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                running = False
            elif event.type == pygame.KEYDOWN:
                if event.key == pygame.K_ESCAPE:
                    running = False

        if port.in_waiting:
            serial_buffer.extend(port.read(port.in_waiting))
            while b'\n' in serial_buffer:
                line, _, remainder = serial_buffer.partition(b'\n')
                serial_buffer = bytearray(remainder)
                msg = line.decode('utf-8', errors='ignore').strip()
                measurements = parse_serial_message(msg)
                if measurements:
                    update_measurement(measurements)

        now = time.monotonic()
        if now - last_print_time >= PRINT_INTERVAL:
            print(f"Current: {current_nA:+.{DISPLAY_DECIMALS}f} nA", flush=True)
            last_print_time = now
        if now - last_udp_time >= UDP_INTERVAL:
            send_udp(current_nA)
            last_udp_time = now
        draw_screen(current_nA)
        # Limit CPU usage
        clock.tick(FPS)

except KeyboardInterrupt:
    print("\nStopping application...")

finally:
    # Stop instrument sampling
    try:
        send_command(STOP_COMMAND)
        time.sleep(0.1)
    except Exception:
        pass
    # Close connections
    if port.is_open:
        port.close()
    sock.close()
    pygame.quit()
    print("9103 disconnected")
    print("Application stopped")
