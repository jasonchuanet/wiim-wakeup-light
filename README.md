# WiiM Wake-up Light for Home Assistant

This custom integration adds one `light` entity for each WiiM Wake-up Light. It uses local HTTPS for control and state. No cloud account or API key is necessary.

The integration leaves these functions to the device or the WiiM app.

- Audio playback
- Alarms and routines
- Sleep timers
- Clock and ambient light controls

## Installation

### HACS

1. Open HACS in Home Assistant.
2. Add [this repository](https://github.com/jasonchuanet/wiim-wakeup-light) as a custom repository in the **Integration** category.
3. Install **WiiM Wake-up Light**.
4. Restart Home Assistant.

### Manual installation

1. Copy `custom_components/wiim_wakeup_light` into the `custom_components` directory of your Home Assistant configuration.
2. Restart Home Assistant.

### First setup

1. Open **Settings → Devices & services → Add integration**.
2. Select **WiiM Wake-up Light**.
3. Enter the local IP address or host name of the lamp.

The integration also supports discovery through `_linkplay._tcp.local.` on the local network. For an existing entry, **Reconfigure** accepts a new address for the same device.

## Light controls

| Home Assistant request | Device behavior |
| --- | --- |
| Turn on | The lamp restores its previous mode. |
| Turn off or set brightness to zero | The integration sends only the power-off command before the state check. |
| Set brightness | The integration converts 1–255 to 1–100%. If the lamp is off, the power command comes first. |
| Set RGB | The integration reads the current brightness. It applies the color and restores that level if it is positive. |
| Set RGB and brightness | The color command comes first. The requested brightness takes precedence over the stored level. |
| Set RGB and an effect | RGB takes precedence. The lamp selects **My favorite**. |
| Select an effect | The integration uses the mode ID from the companion app. An explicit brightness value applies last. |

The integration processes one request at a time for each lamp. A final `getLightInfo` read supplies the state to Home Assistant. A push event between two commands cannot cancel that read.

If the reported value differs from the request, the integration reads the state once more after 250 ms. It does not repeat the write. If the difference persists, the entity shows the reported state and the action returns an error.

## Local protocol

The device uses a self-signed certificate on TCP port 443. The integration disables certificate verification only for the lamp API requests. It rejects redirects.

| Operation | HTTPS method and path | Form body |
| --- | --- | --- |
| Identity | `GET /httpapi.asp?command=getStatusEx` | — |
| State | `GET /httpapi.asp?command=getLightInfo` | — |
| Power | `POST /httpapi.asp?path=wakeuplight` | `command=setLightOn:1` or `command=setLightOn:0` |
| Brightness | `GET /httpapi.asp?command=setLightBrightness:42` | — |
| RGB | `POST /httpapi.asp?path=wakeuplight` | `command=setLightDisplayColor:0001ff` |
| Restore mode | `POST /httpapi.asp?path=wakeuplight` | `command=enterLightMode:6:speed:10:duration:1:style:1` |

The firmware expects literal colons in the form body. It can reject `%3A` with `unknown command`. The RGB field contains six hexadecimal digits without a prefix.

A top-level `state` of zero means success. The power value comes from `params.light_on`. The client reads JSON even if the device omits the JSON content type.

### Observations from a WiiM Wake-up Light

Tests on firmware `Linkplay.4.6.824755` with light API 1.2 used the installed 0.1.2 integration. Home Assistant reported these results.

| Test | Reported result |
| --- | --- |
| RGB (255, 220, 186) and 87% | The lamp reported the requested color at 87%. |
| Brightness at the lower limit | The lamp reported 1%. |
| Brightness only from off | The lamp turned on at 86%. |
| Color only in **My favorite** at 81% | The new color retained 81%. |
| **My favorite** at 74%, then **Restore**, then RGB only | **Restore** used 100%. The next color recalled 74%. |

The results indicate that modes can retain separate levels. A color change can recall a different level before the final brightness command. The integration cannot guarantee a transition without a brief change in brightness.

The app defines 15 mode IDs. The tests above cover **Restore** and **My favorite**. Other modes and the effect parameters need separate device tests.

### Device identity and optional UPnP

Setup checks for `project: WiiM_Light` or `LightApiVersion` and a valid light response. The integration prefers `upnp_uuid` from `getStatusEx`. It can also derive the original device identifier from the 24-digit LinkPlay UUID. Only devices without either identifier need `description.xml` for identification.

The integration uses the same device identifier as the official WiiM integration. It adds no media player.

The integration polls every 15 seconds without a push subscription. With an active subscription, it uses a 60-second recovery interval. The optional `LightManager` service uses TCP port 49152 and a local callback listener. A subscription failure does not block HTTPS control.

## Development

The tests use Python 3.14 and Home Assistant 2026.12.2. They use a simulated lamp and require no access to a physical device.

```bash
uv run --group test python -m pytest
uv run --group test ruff check .
```

## License

MIT
