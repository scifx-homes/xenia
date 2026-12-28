"""Xenia constants."""
DOMAIN = "xenia"

# One config entry ("Xenia") shares out AND holds every connection in.
CONF_LINK = "link"

STORE_VERSION = 1
STORE_KEY = "xenia.shares"
LINK_STORE_KEY = "xenia.links"
ACTIVITY_STORE_KEY = "xenia.activity"
PRESET_STORE_KEY = "xenia.presets"
KEY_STORE = "xenia.key"
# The rollback guard (recovery.py). In `backups/` because Home Assistant restores everything
# EXCEPT that folder (homeassistant/backup_restore.py, KEEP_BACKUPS), so it outlives a restore.
GUARD_FILE = "backups/.xenia-guard.json"
ISSUE_RESTORED = "restored"
ISSUE_KEY = "key_rolled_back"
ISSUE_REACH = "links_cannot_open"
ISSUE_NEW_LINKS = "new_links_restored"

URL_STATIC = "/xenia-static"
PANEL_URL = "xenia"

EVENT_ACCESS = "xenia_access"
EVENT_LINK_STATUS = "xenia_link_status"            # a connection here changed status
EVENT_LINK_UNREACHABLE = "xenia_link_unreachable"  # something was asked of a home that could not be reached
HEARTBEAT_S = 25

PLATFORMS_LINK = ["sensor", "binary_sensor", "switch", "lock", "cover", "button",
                  "light", "fan", "climate", "number", "select",
                  "alarm_control_panel", "media_player", "scene", "event"]

SIGNAL_LINK_ADDED = "xenia_link_added"
