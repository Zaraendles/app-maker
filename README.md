# App Maker — HTML / Website to APK

Turn an HTML folder or a website into a real Android app project
(WebView wrapper). If the Android SDK + Gradle are installed, it builds
the APK for you. Pure Python, no dependencies.

## Quick start (English)

```bash
# From an HTML folder (must contain index.html)
python3 app_maker.py html ./my-website --name "My App"

# From a website URL
python3 app_maker.py website https://example.com --name "My Site"

# Options: --package com.example.myapp  --out output/my-app
#          --fullscreen  --splash  --build (build APK if SDK present)

# Small web dashboard
python3 app_maker.py dashboard        # http://127.0.0.1:8970

# Can this machine build APKs?
python3 app_maker.py check
```

The generated project is a standard Android Studio project:
open the output folder in Android Studio and press Build, or follow
`BUILD.md` inside the project.

## দ্রুত শুরু (বাংলা)

```bash
# HTML folder থেকে app (ভিতরে index.html থাকতে হবে)
python3 app_maker.py html ./my-website --name "My App"

# Website link থেকে app
python3 app_maker.py website https://example.com --name "My Site"

# Dashboard (browser-এ form)
python3 app_maker.py dashboard
```

Project তৈরি হয়ে যাবে `output/` folder-এ। তারপর Android Studio-তে
folder-টা খুলে Build করলেই APK পেয়ে যাবে।

## VPN app maker + proxy checker

Make your own VPN app (your name, your icon) with transparent code —
no hidden server. You supply the proxy list; the tool checks which
proxies are alive, removes the dead ones, ranks the rest by speed,
and puts only the working ones inside the app.

```bash
# 1. Check your proxy list (one per line: socks5://host:port,
#    http://user:pass@host:port, or bare host:port)
python3 app_maker.py proxy-check proxies.txt --out working-proxies.json

# 2. Generate the VPN app project (proxies checked automatically)
python3 app_maker.py vpn --name "My VPN" --proxies proxies.txt
```

### VPN honest limits

- **Proxies are third-party servers.** Your traffic passes through
  whoever runs the proxy; privacy depends entirely on that operator.
  Free/unknown proxies are risky — they can log or tamper with
  traffic. A proxy list is not the same as a reputable paid VPN.
  Only use proxies you trust.
- **Android asks for VPN permission** before the tunnel starts, and
  the user can revoke it any time.
- **Packet forwarding needs a tun2socks native layer** (NDK). The
  generated project has the full VpnService, UI, permission flow and
  checked server list, and marks exactly where tun2socks plugs in.
  It does not pretend a Java stub is a finished tunnel.
- **APK building needs the Android SDK + Gradle** on a computer,
  same as the rest of App Maker.

## Honest limits

- **Project generation works anywhere**, including Termux on a phone.
- **Compiling the APK needs the Android SDK + Gradle + JDK 17.**
  Google does not ship the SDK for Termux/ARM phones, so the final
  build step needs a computer with Android Studio (free), or a cloud
  build service. The tool never pretends an APK was built — it checks
  and tells you plainly.
- The app is a WebView wrapper: your HTML/website runs inside it with
  JavaScript, local storage, back-button history, optional fullscreen
  and splash screen, and an adaptive launcher icon you can replace in
  `app/src/main/res/`.
- For Play Store you need a signed release build (Android Studio:
  Build > Generate Signed App Bundle) and your own keystore.

## Tests

```bash
python3 tests/test_app_maker.py
```

## Example

`examples/hello-html/` is a tiny sample site:

```bash
python3 app_maker.py html examples/hello-html --name "Hello App" --splash
```
