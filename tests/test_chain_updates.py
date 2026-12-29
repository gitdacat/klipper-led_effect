# Host-side checks for LED chain updates. These model Klipper's Dotstar and
# neopixel skip rules without importing or modifying Klipper, and without
# requiring LED hardware.
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from led_effect import ledEffect, ledFrameHandler


class FakeReactor:
    NOW = 0.0
    NEVER = 9999999999999.0

    def __init__(self):
        self.now = 10.0
        self.callbacks = []

    def monotonic(self):
        return self.now

    def register_timer(self, callback, waketime):
        return callback

    def update_timer(self, timer, waketime):
        pass

    def register_callback(self, callback):
        self.callbacks.append(callback)

    def drain(self):
        while self.callbacks:
            self.callbacks.pop(0)(self.now)


class FakeGcode:
    def register_command(self, *args, **kwargs):
        pass

    def register_mux_command(self, *args, **kwargs):
        pass


class FakeTemplate:
    def __init__(self, text):
        self.text = text

    def render(self, context=None):
        return self.text


class FakeMacro:
    def load_template(self, config, name):
        return FakeTemplate(config.get(name))

    def create_template_context(self):
        return {'params': {}, 'rawparams': ''}


class FakeDisplay:
    def get_status(self, eventtime):
        return {'progress': 0}


class FakeHelper:
    def __init__(self, led_count, update_func):
        self.led_count = led_count
        self.led_state = [(0.0, 0.0, 0.0, 0.0)] * led_count
        self.need_transmit = False
        self.update_func = update_func
        self.hold_complete = False
        self.pending = None

    def _check_transmit(self):
        if not self.need_transmit:
            return
        snapshot = self.led_state
        self.need_transmit = False
        if self.hold_complete:
            self.pending = snapshot
            return
        self.update_func(snapshot, None)

    def complete(self):
        snapshot = self.pending
        self.pending = None
        self.update_func(snapshot, None)


class FakeDotstar:
    """Same unchanged-frame check as Klipper's dotstar.update_leds."""

    def __init__(self, led_count=2):
        self.prev_data = None
        self.sends = []
        self.led_helper = FakeHelper(led_count, self.update_leds)
        self.update_leds(self.led_helper.led_state, None)

    def update_leds(self, led_state, print_time):
        if led_state == self.prev_data:
            return
        self.prev_data = led_state
        self.sends.append([tuple(color) for color in led_state])


class FakeNeopixel:
    """Same unchanged-byte check as Klipper's neopixel.send_data."""

    def __init__(self, led_count=2):
        self.old_color_data = None
        self.sends = []
        self.led_helper = FakeHelper(led_count, self.update_leds)
        self.update_leds(self.led_helper.led_state, None)

    def update_leds(self, led_state, print_time):
        color_data = []
        for color in led_state:
            color_data.extend(int(channel * 255. + .5) for channel in color[:3])
        if color_data == self.old_color_data:
            return
        self.old_color_data = color_data
        self.sends.append([tuple(color) for color in led_state])


class FakePrinter:
    def __init__(self):
        self.reactor = FakeReactor()
        self.gcode = FakeGcode()
        self.objects = {
            'gcode': self.gcode,
            'gcode_macro': FakeMacro(),
            'display_status': FakeDisplay(),
        }

    def get_reactor(self):
        return self.reactor

    def lookup_object(self, name, default=None):
        if name in self.objects:
            return self.objects[name]
        return default

    def load_object(self, config, name):
        if name in self.objects:
            return self.objects[name]
        if name == 'led_effect':
            self.objects[name] = ledFrameHandler(config)
            return self.objects[name]
        if name == 'gcode_macro':
            return self.objects[name]
        return None

    def register_event_handler(self, event, callback):
        pass

    def config_error(self, msg):
        return Exception(msg)


class FakeConfig:
    def __init__(self, printer, chain_name, layers, autostart=True):
        self.printer = printer
        self.values = {
            'frame_rate': 24.0,
            'autostart': autostart,
            'run_on_error': False,
            'recalculate': False,
            'heater': None,
            'analog_pin': None,
            'stepper': None,
            'button_pins': None,
            'endstops': '',
            'leds': chain_name,
            'layers': layers,
        }

    def get_printer(self):
        return self.printer

    def get_name(self):
        return 'led_effect test'

    def get(self, key, default=None):
        return self.values.get(key, default)

    def getfloat(self, key, default=None, minval=None, maxval=None):
        return float(self.values.get(key, default))

    def getboolean(self, key, default=None):
        return bool(self.values.get(key, default))

    def getlist(self, key, default=None):
        return default


def start_effect(chain, chain_name, layers):
    printer = FakePrinter()
    printer.objects[chain_name.replace(':', ' ')] = chain
    config = FakeConfig(printer, chain_name, layers, autostart=True)
    effect = ledEffect(config)
    handler = printer.objects['led_effect']
    handler._handle_ready()
    effect._handle_ready()
    return handler, effect


class ChainUpdateTest(unittest.TestCase):
    def test_old_inplace_edit_is_invisible_to_dotstar(self):
        chain = FakeDotstar(led_count=1)
        sends_after_connect = len(chain.sends)

        # Upstream led_effect wrote into the same list Dotstar stored.
        chain.led_helper.led_state[0] = (1.0, 0.0, 0.0, 0.0)
        chain.update_leds(chain.led_helper.led_state, None)

        self.assertEqual(len(chain.sends), sends_after_connect)
        self.assertIs(chain.prev_data, chain.led_helper.led_state)

    def test_autostart_sends_first_dotstar_frame(self):
        chain = FakeDotstar(led_count=2)
        handler, effect = start_effect(
            chain, 'dotstar:panel',
            'static 0 0 top (1.0, 0.0, 0.0)')

        handler._getFrames(handler.reactor.monotonic())

        self.assertTrue(effect.enabled)
        self.assertEqual(chain.sends[-1], [(1.0, 0.0, 0.0, 0.0)] * 2)
        self.assertIsNot(chain.prev_data, None)
        self.assertEqual(chain.prev_data, chain.led_helper.led_state)

    def test_dotstar_skips_unchanged_static_frame(self):
        chain = FakeDotstar(led_count=1)
        handler, effect = start_effect(
            chain, 'dotstar:panel',
            'static 0 0 top (0.0, 1.0, 0.0)')
        handler._getFrames(10.0)
        sends_after_first = len(chain.sends)

        handler._getFrames(10.0 + effect.frameRate)

        self.assertEqual(len(chain.sends), sends_after_first)

    def test_dotstar_sends_when_animation_changes(self):
        chain = FakeDotstar(led_count=1)
        handler, effect = start_effect(
            chain, 'dotstar:panel',
            'gradient 0.2 0.5 top (1.0, 0.0, 0.0),(0.0, 0.0, 1.0)')
        handler._getFrames(10.0)
        first = list(chain.sends[-1])

        handler._getFrames(10.0 + effect.frameRate)

        self.assertNotEqual(chain.sends[-1], first)
        self.assertGreaterEqual(len(chain.sends), 3)

    def test_neopixel_sends_changed_frame_and_skips_repeat(self):
        chain = FakeNeopixel(led_count=1)
        handler, effect = start_effect(
            chain, 'neopixel:panel',
            'static 0 0 top (0.0, 0.0, 1.0)')
        handler._getFrames(10.0)
        sends_after_first = len(chain.sends)

        handler._getFrames(10.0 + effect.frameRate)

        self.assertEqual(chain.sends[-1], [(0.0, 0.0, 1.0, 0.0)])
        self.assertEqual(len(chain.sends), sends_after_first)

    def test_busy_chain_sends_newest_frame_after_previous_finishes(self):
        chain = FakeDotstar(led_count=1)
        handler, effect = start_effect(
            chain, 'dotstar:panel',
            'gradient 0.2 0.5 top (1.0, 0.0, 0.0),(0.0, 0.0, 1.0)')
        chain.led_helper.hold_complete = True

        handler._getFrames(10.0)
        held = chain.led_helper.pending
        handler._getFrames(10.0 + effect.frameRate)
        newest = [tuple(color) for color in chain.led_helper.led_state]

        self.assertEqual(chain.sends, [[(0.0, 0.0, 0.0, 0.0)]])
        self.assertNotEqual([tuple(color) for color in held], newest)

        chain.led_helper.complete()
        handler.reactor.drain()
        chain.led_helper.complete()

        self.assertEqual(chain.sends[-1], newest)


if __name__ == '__main__':
    unittest.main()
