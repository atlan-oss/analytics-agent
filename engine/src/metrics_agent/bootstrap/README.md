# Scripts that run before setup

Keep the source for scripts used by more than one plugin here. They must start
on Python 3.9 with only the standard library and must never import code from
the installed engine. The runtime probe checks imports only after uv has
selected and prepared the locked environment.

Plugins ship byte-for-byte copies of the scripts they use. Settings, feature
names and setup instructions live in each plugin's package_words.py. Use
`python3 tools/shared.py check` to check the copies and
`python3 tools/shared.py update` to refresh them from the engine.
