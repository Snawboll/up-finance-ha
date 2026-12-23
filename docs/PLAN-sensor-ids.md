# Plan: sensors with unique IDs

## Now

The app publishes its `sensor.up_*` entities through Home Assistant's REST states API
(`POST /api/states/<entity_id>`). That works with no integration installed, and a canary check
republishes them within about a minute of a Home Assistant restart. But states set this way have
no unique ID, so they can't be renamed, given an area or hidden in the UI, and they aren't tied to
a device.

## Proposal: MQTT discovery

Publish the same sensors through MQTT discovery when an MQTT broker is configured, and keep the
REST path as the fallback when it isn't.

- One device, "Up Finance", with every sensor on it. `unique_id` is `up_finance_<key>`, where
  `<key>` is today's entity ID without `sensor.` (so `sensor.up_total_balance` keeps its ID).
- State and attributes go to `up_finance/<key>/state` and `up_finance/<key>/attributes`,
  retained, so they survive a broker or HA restart with no republish.
- Discovery configs are retained under `homeassistant/sensor/up_finance/<key>/config` and
  carry `device_class`, `state_class`, `unit_of_measurement` and `icon` as the REST attributes do.
- Options: `mqtt: auto | off`. `auto` uses the Supervisor's MQTT service (`services: mqtt:want`
  in `config.yaml`, details from `http://supervisor/services/mqtt`); without a broker it falls
  back to REST.
- Migration: on first MQTT publish, the REST-set states are left to disappear at the next HA
  restart; entity IDs stay the same, so dashboards and automations keep working.
- Needs an MQTT client. The app is standard-library only today, so either vendor a small
  publish-only client or add `paho-mqtt` to the image.

Rough effort: half a day with tests (fake broker in the unit tests).

## Smaller, separate

The report sensors (`sensor.up_report_*`) carry large attributes and change on every sync, so
the recorder stores a copy each time. Excluding them in the recorder's `exclude` settings stops
that without losing anything, since the app's own database holds the history.
