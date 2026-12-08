
import serial
import time

SERIAL_PORT = "/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_AG0L3I63-if00-port0"  # on linux:  "/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_AG0L3I63A-if00-port0"
BAUDRATE = 57600

OVERSAMPLING = 32             # Digital filter: F032
SAMPLE_COMMAND = "I0100" # Standard sampling command ("i" should be for high-speed, but it doesnt work...)

INPUT_MODE = 0                # G0 = Normal input
BIAS_MODE = 0                 # B0 = Bias off

PRINT_DECIMALS = 3
current_nA = 0.0              # Latest measured current in nA

port = serial.Serial(
    SERIAL_PORT,
    baudrate=BAUDRATE,
    bytesize=serial.EIGHTBITS,
    parity=serial.PARITY_NONE,
    stopbits=serial.STOPBITS_ONE,
    timeout=1
)

def send_command(command):
    port.write(bytes('&' + command + '\n', 'utf-8'))

# DEVICE INITIALIZATION
send_command('R0')                         # Auto range
time.sleep(0.1)
send_command(f'F{OVERSAMPLING:03d}')        # Digital filter
time.sleep(0.1)
send_command(f'G{INPUT_MODE}')             # Input mode
time.sleep(0.1)
send_command(f'B{BIAS_MODE}')               # Bias
time.sleep(0.1)
send_command(SAMPLE_COMMAND)                # Start sampling


# MEASUREMENT LOOP
print("\n9103 sampling started")
print("Press Ctrl+C to stop\n")

try:
    while True:
        msg = port.readline().decode('utf-8', errors='ignore').strip()
        if not msg.startswith('&S='):
            continue
        fields = msg.split(',')
        if len(fields) < 4:
            continue
        try:
            measurement = float(fields[2])
            units = fields[3]
            # Convert to nA
            if units == 'A':
                current_nA = measurement * 1e9
            elif units == 'mA':
                current_nA = measurement * 1e6
            elif units == 'uA':
                current_nA = measurement * 1e3
            elif units == 'nA':
                current_nA = measurement
            elif units == 'pA':
                current_nA = measurement * 1e-3
            else:
                continue
            print(f"Current: {current_nA:.{PRINT_DECIMALS}f} nA")
        except ValueError:
            continue

except KeyboardInterrupt:
    print("\nStopping sampling...")

finally:
    send_command('I0000')
    port.close()
    print("9103 disconnected")
