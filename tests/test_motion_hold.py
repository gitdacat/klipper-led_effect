# Tests for LED transmit deferral. These stay inside the led_effect repo
# and do not import or modify Klipper.
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from led_effect import ledFrameHandler


class FakeReactor:
    NOW = 0.0
    NEVER = 9999999999999.0

    def __init__(self):
        self.callbacks = []
        self.now = 1.0

    def monotonic(self):
        return self.now

    def register_callback(self, callback):
        self.callbacks.append(callback)

    def drain(self):
        while self.callbacks:
            callback = self.callbacks.pop(0)
            callback(self.now)


class FakeGcode:
    def register_command(self, *args, **kwargs):
        pass


class FakePrinter:
    def __init__(self):
        self.reactor = FakeReactor()
        self.gcode = FakeGcode()

    def get_reactor(self):
        return self.reactor

    def lookup_object(self, name, default=None):
        if name == 'gcode':
            return self.gcode
        return default

    def load_object(self, config, name):
        return None

    def register_event_handler(self, event, callback):
        pass


class FakeConfig:
    def get_printer(self):
        return self.printer


class FakeToolhead:
    def __init__(self, busy):
        self.busy = busy

    def check_busy(self, eventtime):
        if self.busy:
            return 2.0, 1.0, False
        return 1.0, 1.0, True


class FakeHelper:
    def __init__(self, colors):
        self.led_state = list(colors)
        self.need_transmit = False
        self.sent = []
        self.update_func = self._update
        self.hold_complete = False
        self.pending = None

    def _update(self, led_state, print_time):
        self.sent.append(list(led_state))

    def _check_transmit(self):
        if not self.need_transmit:
            return
        snapshot = list(self.led_state)
        self.need_transmit = False
        if self.hold_complete:
            self.pending = snapshot
            return
        self.update_func(snapshot, None)

    def complete(self):
        snapshot = self.pending
        self.pending = None
        self.update_func(snapshot, None)


class FakeChain:
    def __init__(self, colors):
        self.led_helper = FakeHelper(colors)
        self.prev_data = list(colors)


def make_handler(busy=False):
    printer = FakePrinter()
    config = FakeConfig()
    config.printer = printer
    handler = ledFrameHandler(config)
    handler.reactor = printer.reactor
    handler.toolhead = FakeToolhead(busy)
    return handler


class MotionHoldTest(unittest.TestCase):
    def test_defers_transmit_while_moving(self):
        handler = make_handler(busy=True)
        chain = FakeChain([(0.0, 0.0, 0.0, 0.0)])
        chain.led_helper.led_state = [(1.0, 0.0, 0.0, 0.0)]

        handler._request_transmit(chain, eventtime=1.0)

        self.assertEqual(chain.led_helper.sent, [])
        self.assertTrue(handler._chain_tx[chain]['dirty'])

        handler.toolhead.busy = False
        handler._flush_deferred(1.0)

        self.assertEqual(chain.led_helper.sent, [[(1.0, 0.0, 0.0, 0.0)]])
        self.assertFalse(handler._chain_tx[chain]['dirty'])

    def test_drops_stale_frame_while_transmit_is_busy(self):
        handler = make_handler(busy=False)
        chain = FakeChain([(0.0, 0.0, 0.0, 0.0)])
        chain.led_helper.hold_complete = True

        chain.led_helper.led_state = [(1.0, 0.0, 0.0, 0.0)]
        handler._request_transmit(chain, eventtime=1.0)
        chain.led_helper.led_state = [(0.0, 1.0, 0.0, 0.0)]
        handler._request_transmit(chain, eventtime=1.0)

        self.assertEqual(chain.led_helper.sent, [])
        chain.led_helper.complete()
        handler.reactor.drain()
        chain.led_helper.complete()

        self.assertEqual(chain.led_helper.sent, [
            [(1.0, 0.0, 0.0, 0.0)],
            [(0.0, 1.0, 0.0, 0.0)],
        ])

    def test_skips_unchanged_frame(self):
        handler = make_handler(busy=False)
        chain = FakeChain([(0.2, 0.0, 0.0, 0.0)])
        handler._request_transmit(chain, eventtime=1.0)
        handler._request_transmit(chain, eventtime=1.0)
        self.assertEqual(len(chain.led_helper.sent), 1)

    def test_effect_not_due_does_not_request_update(self):
        from led_effect import ledEffect

        class FrameOnly:
            pass

        effect = FrameOnly()
        effect.enabled = True
        effect.fadeValue = 1.0
        effect.nextEventTime = 2.0
        effect.frameRate = 0.5
        effect.frame = [0.0, 0.0, 0.0, 0.0]
        effect.ledCount = 1
        effect.layers = []
        effect.fadeEndTime = 0.0
        effect.fadeTime = 0.0
        effect.handler = type('H', (), {'reactor': FakeReactor()})()
        effect.blendingModes = {}

        frame, update = ledEffect.getFrame(effect, 1.0)
        self.assertFalse(update)
        self.assertEqual(effect.nextEventTime, 2.0)

    def test_dotstar_prev_data_is_left_alone(self):
        handler = make_handler(busy=False)
        chain = FakeChain([(0.0, 0.0, 0.0, 0.0)])
        previous = chain.prev_data
        chain.led_helper.led_state = [(0.0, 0.0, 1.0, 0.0)]
        handler._request_transmit(chain, eventtime=1.0)
        self.assertIs(chain.prev_data, previous)
        self.assertIsNot(chain.led_helper.led_state, previous)


if __name__ == '__main__':
    unittest.main()
