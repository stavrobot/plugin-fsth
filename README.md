# plugin-fsth

Lists the on-duty pharmacies that the Pharmacists' Association of Thessaloniki publishes on [efimeries.fsth.gr](https://efimeries.fsth.gr), for a date and optionally a time.

Nothing is needed before installing: the plugin has no account, key or service behind it.

## Install

Tell Stavrobot to install `https://github.com/stavrobot/plugin-fsth`.

## Configuration

- `area` (optional): the area whose pharmacies are listed when a tool call does not name one. Pick one of the ten areas the association publishes lists for, such as `Πολεοδομικό Συγκρότημα Θεσσαλονίκης` (the default, the urban area of Thessaloniki) or `Δήμος Θέρμης`. There is nothing to look up: the choices are in the plugin's settings.

## Tools

- `find_on_duty_pharmacies`: returns the on-duty pharmacies for a date, grouped by the sections the site shows (morning shift, evening shift, overnight shift, extra Saturday shift), each with its area, name, address, phone number and a Google Maps link. Give it a time to get only the sections open then, and an area to use one other than the configured one.

The list only ever contains on-duty pharmacies. During normal shop hours most pharmacies are open and are not on it, so a short or empty list at 10:00 on a weekday does not mean that nothing is open.
