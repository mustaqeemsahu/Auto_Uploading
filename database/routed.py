"""Hindi data lives in its own database, but a few things are shared with English.

RoutedStore looks like a normal MongoStore. Calls for the SHARED names go to the
main (English) database; everything else (episodes, anime channels, cursors,
/finish jobs, batch channel, learned source channels) goes to the Hindi database.
"""

# Posters, stickers and the log channel are set once with the same commands and
# used by both languages.
SHARED = frozenset({
    "set_poster", "get_poster", "set_default_poster", "get_default_poster",
    "set_episode_poster", "get_episode_poster", "set_next_episode_poster",
    "get_next_episode_poster", "set_post_sticker", "get_post_sticker",
    "set_season_sticker", "get_season_sticker", "set_end_sticker", "get_end_sticker",
    "set_network_poster", "get_network_poster", "set_log_channel", "get_log_channel",
})


class RoutedStore:
    def __init__(self, shared, own):
        self._shared = shared
        self._own = own

    @property
    def own(self):
        return self._own

    def __getattr__(self, name):
        target = self._shared if name in SHARED else self._own
        return getattr(target, name)
