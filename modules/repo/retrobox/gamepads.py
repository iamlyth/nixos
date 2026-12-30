"""Discover only the gamepads in this client, using the emulators' pinned SDL3."""
import ctypes as c


def _reserve(sdl, device, used):
    index = sdl.SDL_GetJoystickPlayerIndexForID(device)
    if index < 0 or index in used:
        index = 0
        while index in used:
            index += 1
    used.add(index)
    return index


def detect(bundle):
    sdl = c.CDLL(str(bundle / "lib/libSDL3.so.0"))
    sdl.SDL_Init.argtypes = [c.c_uint32]
    sdl.SDL_Init.restype = c.c_bool
    sdl.SDL_GetJoysticks.argtypes = [c.POINTER(c.c_int)]
    sdl.SDL_GetJoysticks.restype = c.POINTER(c.c_uint32)
    sdl.SDL_IsGamepad.argtypes = [c.c_uint32]
    sdl.SDL_IsGamepad.restype = c.c_bool
    sdl.SDL_GetJoystickPlayerIndexForID.argtypes = [c.c_uint32]
    sdl.SDL_GetJoystickPlayerIndexForID.restype = c.c_int
    sdl.SDL_GetGamepadNameForID.argtypes = [c.c_uint32]
    sdl.SDL_GetGamepadNameForID.restype = c.c_char_p
    sdl.SDL_free.argtypes = [c.c_void_p]
    sdl.SDL_free.restype = sdl.SDL_Quit.restype = None
    if not sdl.SDL_Init(0x00002000):  # SDL_INIT_GAMEPAD
        raise RuntimeError("Cannot initialize SDL gamepads")
    count = c.c_int()
    ids = sdl.SDL_GetJoysticks(c.byref(count))
    try:
        if not ids:
            raise RuntimeError("Cannot list SDL joysticks")
        # SDL3 delivers raw joystick events to PCSX2 before gamepad-added events.
        used = set()
        gamepads = []
        for device in ids[:count.value]:
            if sdl.SDL_IsGamepad(device):
                gamepads.append(device)
            else:
                _reserve(sdl, device, used)

        pads = []
        for device in gamepads:
            index = _reserve(sdl, device, used)
            if len(pads) == 4:
                continue
            name = sdl.SDL_GetGamepadNameForID(device)
            if not name:
                raise ValueError("Missing SDL gamepad name")
            pads.append((index, name.decode()))
        return pads
    finally:
        sdl.SDL_free(ids)
        sdl.SDL_Quit()
