# Integrated check: real Klippy, this led_effect module, and Klipper AVR
# firmware running in simulavr. Host-only fakes cannot see MCU command
# handling, neopixel_send replies, or pin output.
#
# Required environment:
#   KLIPPER_SRC              Klipper checkout with klippy dependencies installed
#   KLIPPER_MCU_ELF          atmega644p firmware built with CONFIG_SIMULAVR=y
#   SIMULAVR_PYTHONPATH      directory that contains the pysimulavr module
#
# Optional:
#   SIMULAVR_RATE            pacing rate passed to avrsim.py (default 1.0)
import ast
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
LED_EFFECT = os.path.join(ROOT, 'src', 'led_effect.py')


def _env(name):
    value = os.environ.get(name, '').strip()
    return value or None


def _missing_reason():
    klipper = _env('KLIPPER_SRC')
    elf = _env('KLIPPER_MCU_ELF')
    sim = _env('SIMULAVR_PYTHONPATH')
    if not klipper or not os.path.isfile(os.path.join(klipper, 'klippy', 'klippy.py')):
        return 'KLIPPER_SRC must point at a Klipper checkout'
    if not elf or not os.path.isfile(elf):
        return 'KLIPPER_MCU_ELF must point at simulavr firmware'
    if not sim or not os.path.isdir(sim):
        return 'SIMULAVR_PYTHONPATH must contain pysimulavr'
    avrsim = os.path.join(klipper, 'scripts', 'avrsim.py')
    if not os.path.isfile(avrsim):
        return 'Klipper checkout is missing scripts/avrsim.py'
    return None


def _parse_colors(line, key):
    marker = key + '='
    start = line.find(marker)
    if start < 0:
        raise AssertionError('missing %s in %r' % (key, line))
    start += len(marker)
    end = line.find(' dot=', start) if key == 'neo' else len(line)
    return ast.literal_eval(line[start:end].strip())


def _is_black(colors):
    return all(tuple(color) == (0.0, 0.0, 0.0, 0.0) for color in colors)


@unittest.skipIf(_missing_reason() is not None, _missing_reason() or '')
class KlipperSimulavrIntegration(unittest.TestCase):
    def test_gradient_reaches_avr_mcu(self):
        klipper = _env('KLIPPER_SRC')
        elf = _env('KLIPPER_MCU_ELF')
        sim = _env('SIMULAVR_PYTHONPATH')
        rate = os.environ.get('SIMULAVR_RATE', '1.0')
        extras = os.path.join(klipper, 'klippy', 'extras', 'led_effect.py')
        port = '/tmp/led_effect_simulavr'
        work = tempfile.mkdtemp(prefix='led-effect-simulavr-')
        backup = None
        created_link = False
        sim_proc = None
        try:
            if os.path.lexists(extras):
                backup = extras + '.led_effect_test_backup'
                if os.path.lexists(backup):
                    os.remove(backup)
                os.rename(extras, backup)
            os.symlink(LED_EFFECT, extras)
            created_link = True

            config = os.path.join(work, 'printer.cfg')
            gcode = os.path.join(work, 'test.gcode')
            log = os.path.join(work, 'klippy.log')
            with open(config, 'w') as handle:
                handle.write('''[mcu]
serial: %s
baud: 250000

[printer]
kinematics: none
max_velocity: 300
max_accel: 3000

[neopixel panel]
pin: PA3
chain_count: 4
color_order: GRB

[dotstar strip]
data_pin: PC0
clock_pin: PC1
chain_count: 4

[led_effect glow]
autostart: true
frame_rate: 20
leds:
    neopixel:panel
    dotstar:strip
layers:
    gradient 2 1 top (1,0,0),(0,0,1)

[gcode_macro DUMP_LEDS]
gcode:
    { action_respond_info("neo=" ~ (printer['neopixel panel'].color_data | string) ~ " dot=" ~ (printer['dotstar strip'].color_data | string)) }
''' % port)
            with open(gcode, 'w') as handle:
                handle.write('G4 P2500\nDUMP_LEDS\nG4 P1500\nDUMP_LEDS\n'
                             'STOP_LED_EFFECTS\nG4 P800\nDUMP_LEDS\n')

            env = os.environ.copy()
            env['PYTHONPATH'] = sim
            sim_proc = subprocess.Popen(
                [sys.executable, os.path.join(klipper, 'scripts', 'avrsim.py'),
                 '-m', 'atmega644', '-s', '16000000', '-b', '250000',
                 '-r', rate, '-p', port, elf],
                cwd=klipper, env=env,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                start_new_session=True)
            deadline = time.time() + 10
            while time.time() < deadline and not os.path.exists(port):
                if sim_proc.poll() is not None:
                    output = sim_proc.stdout.read().decode('utf-8', 'replace')
                    self.fail('avrsim exited before creating %s:\n%s' % (port, output))
                time.sleep(0.05)
            self.assertTrue(os.path.exists(port), 'simulavr serial port was not created')

            result = subprocess.run(
                [sys.executable, os.path.join(klipper, 'klippy', 'klippy.py'),
                 config, '-i', gcode, '-l', log],
                cwd=klipper, timeout=120,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            with open(log) as handle:
                text = handle.read()
            self.assertEqual(result.returncode, 0, result.stdout + '\n' + text)
            self.assertIn("Loaded MCU 'mcu'", text)
            self.assertIn('atmega644p', text)
            self.assertNotIn('Printer is shutdown', text)
            self.assertNotIn('Timer too close', text)

            dumps = [line for line in text.splitlines() if line.startswith('neo=')]
            self.assertGreaterEqual(len(dumps), 3, text)
            first_neo = _parse_colors(dumps[0], 'neo')
            first_dot = _parse_colors(dumps[0], 'dot')
            second_neo = _parse_colors(dumps[1], 'neo')
            second_dot = _parse_colors(dumps[1], 'dot')
            stopped_neo = _parse_colors(dumps[2], 'neo')
            stopped_dot = _parse_colors(dumps[2], 'dot')
            self.assertFalse(_is_black(first_neo), dumps[0])
            self.assertFalse(_is_black(first_dot), dumps[0])
            self.assertNotEqual(first_neo, second_neo, dumps)
            self.assertNotEqual(first_dot, second_dot, dumps)
            self.assertTrue(_is_black(stopped_neo), dumps[2])
            self.assertTrue(_is_black(stopped_dot), dumps[2])

            failures = text.count('Neopixel update did not succeed')
            # simulavr can miss a WS2812 timing window when the host is busy.
            # A live MCU still has to accept the surrounding updates.
            self.assertLess(failures, 8, 'neopixel sends kept failing:\n' + text)
        finally:
            if sim_proc is not None:
                if sim_proc.poll() is None:
                    os.killpg(sim_proc.pid, signal.SIGTERM)
                    try:
                        sim_proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        os.killpg(sim_proc.pid, signal.SIGKILL)
                        sim_proc.wait(timeout=5)
                if sim_proc.stdout is not None:
                    sim_proc.stdout.close()
            if created_link and os.path.lexists(extras):
                os.remove(extras)
            if backup and os.path.lexists(backup):
                os.rename(backup, extras)
            shutil.rmtree(work, ignore_errors=True)
            if os.path.lexists(port):
                os.remove(port)


if __name__ == '__main__':
    reason = _missing_reason()
    if reason:
        sys.stderr.write(reason + '\n')
        sys.exit(2)
    unittest.main()
