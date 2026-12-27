"""Cloudflare Web Analytics beacon, carried by every page in docs/.

It counts page views without cookies or other browser storage (see docs/privacy.html, section 3).
The token is the site tag Cloudflare shows under Web Analytics, one per website address; it is public by design, since every
visitor's browser reads it. Never add the beacon to pare/report: reports are the user's own files.
"""

TOKEN = "13b93f41ecff448898b4302efac6a639"

BEACON = ("<script type=\"module\" src=\"https://static.cloudflareinsights.com/beacon.min.js\" "
          "data-cf-beacon='{\"token\": \"" + TOKEN + "\"}'></script>")
