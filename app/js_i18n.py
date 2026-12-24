# SPDX-FileCopyrightText: 2026 missing-foss
#
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The strings index.html's app reads, in the request's language. A module
of its own so code other than the page (the App API's notifications) can
read the same strings without importing main, which runs as __main__."""

import logging

from flask_babel import get_locale
from flask_babel import gettext as _
from flask_babel import pgettext

_log = logging.getLogger(__name__)


def connect() -> dict:
    """The strings of templates/_page_js.html, on every page that includes
    it: calling the server, and connecting Plex and Jellyfin."""
    return {
        "locale": str(get_locale()),
        # The messages of api() and showApiError().
        "networkError": _("Can't reach the server. Check the connection and try again."),
        "requestFailedStatus": _("Something went wrong (HTTP {status})."),
        "unexpectedResponse": _("The server sent an unexpected response."),
        # Connect Plex, on the library source card (plex_link.py).
        "plexConnect": _("Connect Plex…"),
        "plexConnectAgain": _("Connect again…"),
        "plexWaiting": _("Waiting for your approval at plex.tv"),
        "plexConnected": _("Connected on {date}, to the Plex server “{server}”"),
        "plexConnectedAs": _("Connected on {date} as {account}, to the Plex server “{server}”"),
        "plexChoose": _("Allowed at plex.tv: which server?"),
        "plexChooseAs": _("Allowed at plex.tv as {account}: which server?"),
        "plexServerYours": _("yours"),
        "plexServerSharedBy": _("shared with you by {owner}"),
        "plexServerShared": _("shared with you"),
        "plexExpires": {
            "one": _("The request expires at {time} (in {n} minute)."),
            "other": _("The request expires at {time} (in {n} minutes)."),
        },
        # Jellyfin's Quick Connect, on the library source card (jellyfin_link.py).
        "jellyfinConnect": _("Connect with Quick Connect…"),
        "jellyfinConnectAgain": _("Connect again…"),
        "jellyfinWaiting": _("Waiting for you to approve the code"),
        "jellyfinConnectedAs": _("Connected on {date} as {account}"),
        "jellyfinDeviceNote": _("Trobar shows as a device of {account} under Dashboard › Devices. Removing it there also ends the connection."),
        "jellyfinExpires": {
            "one": _("The code expires at {time} (in {n} minute). This page updates by itself once you approve."),
            "other": _("The code expires at {time} (in {n} minutes). This page updates by itself once you approve."),
        },
    }


def build() -> dict:
    """Strings needed by index.html's Alpine app() for client-side dynamic
    content (relative-time, confirm/alert dialogs, catch-block wrappers) —
    resolved through the same gettext() catalog as every server-rendered
    string, so client and server never disagree on language for a request."""
    return {
        **connect(),
        "tabs": {
            "library": _("Library"),
            "playlists": _("Playlists"),
            "selections": _("Sync"),
            "suggestions": _("Suggestions"),
            "devices": _("Devices"),
        },
        "themeOptions": {
            "auto": _("System"),
            "light": _("Light"),
            "dark": _("Dark"),
        },
        # The brand themes' names are proper names (brand/BRAND.md) and stay
        # as they are in every language; their one-line character translates.
        "brandOptions": {
            "troubadour": _("Default · cream"),
            "nuech": _("Night · dark only"),
            "garriga": _("Sage · olive"),
            "peira": _("Stone · terracotta"),
            "contraste": _("High contrast · dark only"),
        },
        "deviceType": {
            "phone": _("Phone"), "tablet": _("Tablet"),
            "watch": _("Smartwatch"), "dap": _("Dedicated audio player"),
            # #218: relabelled from "SD card / USB storage" — a local-folder
            # target (device_type 'folder', below) used to have nowhere to
            # go but this bucket, so the old wording overclaimed what it
            # covered. The stored value is unchanged, existing devices are
            # unaffected.
            "sdcard": _("Removable storage"),
            "folder": _("Local folder"),
        },
        # Home dashboard widget catalog labels — keyed by the ids of
        # DASHBOARD_WIDGET_CATALOG; a test holds the two together.
        "widgets": {
            "library": _("Library"),
            "devices": _("Devices"),
            "suggestions": _("Suggestions"),
            "recently_added": _("Recently added"),
            "recently_released": _("Recently released"),
            "most_played": _("Most played"),
            "administration": _("Administration"),
        },
        # #263: accessible labels for the Preferences widget-reorder buttons
        # — dynamic (which widget), so can't be a static Jinja _() call in
        # the template like most of this file's strings.
        "moveWidgetUp": _("Move {name} up"),
        "moveWidgetDown": _("Move {name} down"),
        # #265: the storage-breakdown bar's aria-label, spelling out what the
        # segments are for anyone not reading the colors (screen reader, or
        # just someone who wants the numbers) — same role="img" + text-label
        # pattern as the Library widget's codec/decade charts.
        # Music already in the sync folder that Trobar did not put there.
        # "Max music size" is the limit on that folder, so this counts
        # against it -- named for what it is from the user's side rather
        # than as "foreign", which is our word for it and not theirs.
        "storageForeignShare": _("{gb} GB already in the folder"),
        "foreignBytesUnmeasured": _(
            "This device hasn't reported what else is in its music folder yet, so "
            "anything already there isn't counted against the limit."),
        "folderOverLimit": _(
            "The music folder holds {used} GB, over its {max} GB limit — including "
            "music Trobar didn't put there."),
        "storageManualShare": _("{gb} GB manual picks"),
        "storageAutofitShare": _("{gb} GB auto-fit (up to {pct}%)"),
        "storageFreeShare": _("{gb} GB headroom"),
        "providerState": {
            "paired": _("Connected"),
            "pending_approval": _("Awaiting approval"),
            "disconnected": _("Disconnected"),
        },
        # Administration > Configuration's collapsible sections: the names
        # (for "unsaved changes in …"), the one-line summary each header
        # shows, and the warnings that stay on a header even when its
        # section is collapsed.
        "configSectionNames": {
            "library": _("Library"),
            "sources": _("Playlist sources"),
            "playlists": _("Playlists"),
            "listening": _("Listening"),
            "devices": _("Devices"),
            "maintenance": _("Maintenance"),
            "security": _("Security"),
        },
        # Change library source dialog.
        "switchSteps": {
            "choose": _("Choose"),
            "connect": _("Connect"),
            "review": _("Review and confirm"),
            "done": _("Done"),
        },
        "switchChooseIntro": _("Where should Trobar read your library's playlists from? {current}, the current source, isn't listed."),
        "switchNeeds": _("Needs: {needs}"),
        "sourceAddLocalName": _("Playlist files on disk"),
        "sourceAddLocalGets": _("Playlists from an extra folder, or from an exported iTunes or Apple Music library. Playlist files under your music folder are always read."),
        "sourceAddLocalNeeds": _("the folder's or the file's path"),
        "sourceAddMaGets": _("The playlists of a Music Assistant server."),
        "streamAddTidalGets": _("Your Tidal playlists sync as yours, and you can share playlists with other members."),
        "streamAddTidalNeeds": _("a Tidal account: you sign in at Tidal."),
        "streamAddSpotifyGets": _("Your Spotify playlists sync as yours."),
        "streamAddSpotifyNeeds": _("a Spotify account: you sign in at Spotify."),
        "streamAddSubsonicGets": _("The playlists you keep in this server's Navidrome sync as yours, private ones staying private."),
        "streamAddSubsonicNeeds": _("your Navidrome username and password. The password is checked once and never stored."),
        "streamAddPlexGets": _("The playlists you keep in this household's Plex sync as yours, private to you until you share them."),
        "streamAddPlexNeeds": _("signing in at plex.tv with your own Plex account. Trobar keeps a key to this household's server only."),
        "streamAddJellyfinGets": _("The playlists you keep in this household's Jellyfin sync as yours."),
        "streamAddJellyfinNeeds": _("approving a Quick Connect code in a Jellyfin app where you're signed in. Trobar keeps no key of yours."),
        "scrobAddLastfmGets": _("Your plays and loved tracks. Connected, it also receives the plays from your devices."),
        "scrobAddLastfmNeeds": _("your Last.fm username; to send plays, signing in at Last.fm."),
        "scrobAddLbGets": _("Your plays. With your user token, it also receives the plays from your devices."),
        "scrobAddLbNeeds": _("your ListenBrainz username; to send plays, your user token."),
        "scrobAddMalojaGets": _("Your plays, from your own Maloja server. With an API key, it also receives the plays from your devices."),
        "scrobAddMalojaNeeds": _("your Maloja server's address; to send plays, an API key."),
        "scrobAddKoitoGets": _("Your plays, from your own Koito server. Trobar only reads it."),
        "scrobAddKoitoNeeds": _("your Koito server's address; if its login gate is on, an API key."),
        "scrobStatusSends": _("{name} · plays from your devices can go here"),
        "confirmRemoveScrobbler": _("Remove your {service} account from Trobar? Its fields and any stored key are cleared."),
        "sourceAddMaNeeds": _("its address and a long-lived token"),
        "sourceAddTidalGets": _("Each member's own Tidal playlists, once they connect their account."),
        "sourceAddTidalNeeds": _("an app registered at developer.tidal.com: its client ID and secret"),
        "sourceAddSpotifyName": _("Spotify (experimental)"),
        "sourceAddSpotifyGets": _("Each member's own Spotify playlists, once they connect their account."),
        "sourceAddSpotifyNeeds": _("an app registered at developer.spotify.com: its client ID and secret"),
        "mirrorAddFolderName": _("A folder of .m3u files"),
        "mirrorAddFolderGets": _("Each mirrored playlist as a .m3u file Trobar keeps up to date, for any player that reads the folder."),
        "mirrorAddFolderNeeds": _("a folder Trobar can write to"),
        "mirrorAddSubsonicGets": _("Each mirrored playlist as a playlist on a Subsonic or Navidrome server."),
        "mirrorAddSubsonicNeeds": _("its address, a username and a password"),
        "mirrorAddJellyfinGets": _("Each mirrored playlist as a playlist on a Jellyfin server."),
        "mirrorAddJellyfinNeeds": _("its address, an API key and a username"),
        "mirrorAddEmbyGets": _("Each mirrored playlist as a playlist on an Emby server."),
        "mirrorAddEmbyNeeds": _("its address, an API key and a username"),
        "mirrorAddPlexGets": _("Each mirrored playlist as a playlist on a Plex server, owned by the token's account."),
        "mirrorAddPlexNeeds": _("its address and a Plex token"),
        # The providers docs table's "What you get / What it needs".
        "switchProviders": {
            "filesystem": {"gets": _("Library browsing and sync, zero dependencies"),
                           "needs": _("nothing, just the music folder")},
            "roon": {"gets": _("Playlists, live pairing status"), "needs": _("a Roon Core on the LAN")},
            "jellyfin": {"gets": _("Playlists"), "needs": _("server URL, and your approval with Quick Connect (or an API key)")},
            "emby": {"gets": _("Playlists"), "needs": _("server URL, API key and username")},
            "plex": {"gets": _("Playlists"), "needs": _("server URL, and your approval at plex.tv (or a token)")},
            "lms": {"gets": _("Playlists"), "needs": _("server URL (and user and password if secured)")},
            "subsonic": {"gets": _("Playlists"), "needs": _("server URL, user and password")},
            "music_assistant": {"gets": _("Playlists, and a mirror target"),
                                "needs": _("server URL and a long-lived token")},
        },
        "switchField": {
            "host": _("Roon host"),
            "port": _("Port"),
            "url": _("Server URL"),
            "username": _("Username"),
            "password": _("Password"),
            "api_key": _("API key"),
            "token": _("Token"),
            "usernameOptional": _("Username (optional)"),
            "passwordOptional": _("Password (optional)"),
        },
        "switchConnectIntro": _("Enter {provider}'s connection details and test them."),
        "switchPasteToken": _("Paste a Plex token instead"),
        "switchPasteKey": _("Paste an API key instead"),
        "switchLinkIntro": _("Type {provider}'s address, then connect."),
        "switchFilesystemNothing": _("Nothing to connect: Filesystem reads playlists from the music folder Trobar already uses."),
        "switchSetupGuide": _("{provider} setup guide"),
        "switchTest": _("Test connection"),
        "switchTesting": _("Testing…"),
        "switchTestFirst": _("Test the connection to continue."),
        "switchConnectFirst": _("Connect to continue."),
        "switchTestOk": _("✓ Connected"),
        "switchTestReachable": _("✓ Roon Core reachable. After the switch, approve Trobar in Roon (Settings, Extensions)."),
        "switchTestFailed": _("Couldn't connect with these details."),
        "switchReviewIntro": _("Nothing has changed yet. This is what switching from {from} to {to} does, counted on this server just now. Only {from}'s own playlists are affected."),
        "switchRemovedHead": {
            "one": _("Removed: {n} playlist from {from}"),
            "other": _("Removed: {n} playlists from {from}"),
        },
        "switchRemovedNone": _("Removed: no playlists, {from} has none of its own"),
        "switchCarriedHead": {
            "one": _("Carried over: {n} of {from}'s {of} playlists"),
            "other": _("Carried over: {n} of {from}'s {of} playlists"),
        },
        "switchCarriedWhat": _("{to} has a playlist with the same name, owner and most of the same tracks. Each keeps its device selections, mirroring, shared/private choice and excluded gaps. Its tracks are refreshed from {to} on the first sync."),
        "switchRemovedNotThere": {
            "one": _("Removed: {n} playlist {to} doesn't have"),
            "other": _("Removed: {n} playlists {to} doesn't have"),
        },
        "switchCarryNone": _("{to} has no playlist with the same name, owner and most of the same tracks."),
        "switchCarryRoon": _("None can be carried over: Roon can't list its playlists until Trobar is approved in Roon, after the switch."),
        "switchCarryFailed": _("None can be carried over: {to} couldn't list its playlists just now. Go back and test again to retry."),
        "switchCarryListed": _("None can be carried over: {to}'s playlists are already in Trobar as playlists of their own."),
        "switchDoneCarried": {
            "one": _("{n} playlist was carried over, with its settings."),
            "other": _("{n} playlists were carried over, with their settings."),
        },
        "switchRemovedNoneMerged": _("Removed: no playlists. The .m3u folder's playlists stay: they are read whichever source is active."),
        "switchRemovedMirrored": {
            "one": _("Mirroring was on for {n} of them; its mirrored copies are removed too."),
            "other": _("Mirroring was on for {n} of them; their mirrored copies are removed too."),
        },
        "switchDeviceHas": {
            "one": _("{name} has {n} of them selected."),
            "other": _("{name} has {n} of them selected."),
        },
        "switchDevicesConsequence": _("Those selections are removed with the playlists. On each device's next sync, Trobar removes those playlist files, and any tracks no other selection keeps on the device."),
        "switchImages": _("Also the artist-image cache: images are fetched again from {to}."),
        "switchUntouchedPlaylists": {
            "one": _("{n} playlist from other sources, with its settings: {sources}."),
            "other": _("{n} playlists from other sources, with all their settings: {sources}."),
        },
        "switchKeptFrom": _("{n} from {source}"),
        "switchSources": {
            "filesystem": _("the .m3u folder and iTunes"),
            "music_assistant": _("Music Assistant"),
            "tidal": _("linked Tidal accounts"),
            "spotify": _("linked Spotify accounts"),
            "ytmusic": _("YouTube Music subscriptions"),
            "spotify_public": _("Spotify playlist links"),
            "tidal_public": _("Tidal playlist links"),
            "other": _("no recorded source"),
        },
        "switchUntouchedRest": _("The library, users and devices; artist, album and track selections; listening history; every other setting on this page."),
        "switchNothingSaved": _("Nothing is saved until the last step."),
        "switchLinkUndone": _("The library source changes only at the last step. Cancel undoes a connection made here."),
        "switchLinkReplaces": _("The library source changes only at the last step. Connecting replaces the token or API key saved before, and Cancel doesn't bring it back."),
        "switchConfirm": _("Switch to {provider}"),
        "switchSwitching": _("Switching…"),
        "switchDoneHead": _("✓ Switched to {provider}"),
        "switchDoneRemoved": {
            "one": _("{n} playlist from the old source was removed."),
            "other": _("{n} playlists from the old source were removed."),
        },
        "switchDoneDevices": {
            "one": _("{n} device had playlist selections removed; its next sync drops those files."),
            "other": _("{n} devices had playlist selections removed; their next sync drops those files."),
        },
        # The connection of the source being left: keep it or remove it.
        "oldHead": _("Trobar's connection to {from}"),
        "oldUnused": _("Nothing uses it once {to} is the library source."),
        "oldMirror": _("Your playlist mirror to {from} has its own connection. It goes on whichever you choose."),
        "oldMembers": {
            "one": _("{n} member connected their own Plex account on their Profile: {names}. Trobar needs both to read their playlists if you come back to Plex."),
            "other": _("{n} members connected their own Plex account on their Profile: {names}. Trobar needs both to read their playlists if you come back to Plex."),
        },
        "oldMusicAssistant": _("Trobar syncs Music Assistant's playlists whatever the library source is."),
        "oldMusicAssistantMirror": _("Your playlist mirror to Music Assistant uses this connection too."),
        "oldRemove": _("Remove it"),
        "oldKeep": pgettext("connection", "Keep it"),
        "oldKeepText": _("If you come back to {from}, there is nothing to connect again."),
        "oldKeepMembers": {
            "one": _("If you come back to Plex, neither you nor {names} has to connect again."),
            "other": _("If you come back to Plex, neither you nor {names} have to connect again."),
        },
        "oldKeepMusicAssistant": _("Its playlists stay in Trobar and go on syncing."),
        "oldRemovePlex": _("Trobar forgets its key. Trobar stays listed in your Plex account until you remove it there, under Authorized Devices."),
        "oldRemovePlexMirror": _("Trobar forgets this key. Leave Trobar under Authorized Devices in your Plex account: the mirror needs it."),
        "oldRemovePlexMembers": {
            "one": _("Trobar forgets its key, and this member's: {names}. Trobar stays listed in each Plex account until its owner removes it there, under Authorized Devices."),
            "other": _("Trobar forgets its key, and these members': {names}. Trobar stays listed in each Plex account until its owner removes it there, under Authorized Devices."),
        },
        "oldRemovePlexMembersMirror": _("Leave it in your own account: the mirror needs it."),
        "oldRemovePlexToken": _("Trobar forgets the token you pasted. The token itself goes on working in Plex."),
        "oldRemovePlexTokenMembers": {
            "one": _("Trobar forgets the token you pasted, and this member's key: {names}. Trobar stays listed in their Plex account until they remove it there, under Authorized Devices."),
            "other": _("Trobar forgets the token you pasted, and these members' keys: {names}. Trobar stays listed in their Plex accounts until they remove it there, under Authorized Devices."),
        },
        "oldRemoveQuickConnect": _("Trobar signs out of Jellyfin, which takes it off Jellyfin's Devices too."),
        "oldRemoveJellyfinKey": _("Trobar forgets the API key. The key goes on working until you delete it in Jellyfin, under Dashboard › API Keys."),
        "oldRemoveEmbyKey": _("Trobar forgets the API key. The key goes on working until you delete it in Emby, under Settings › API Keys."),
        "oldRemoveKeyMirror": _("If the mirror uses the same key, leave it there."),
        "oldRemovePassword": _("Trobar forgets the address, the username and the password."),
        "oldRemoveMusicAssistant": _("Trobar forgets the address and the token. Its playlists stay in Trobar but are no longer updated. The token goes on working until you delete it in your Music Assistant profile."),
        "oldRemoveMusicAssistantMirror": _("Mirroring to it stops."),
        "oldRemoveRoon": _("Trobar forgets the Core's address and its pairing. Trobar stays listed in Roon until you remove it there, under Settings › Extensions."),
        "oldDone": _("Trobar forgot its connection to {from}."),
        "oldDonePlex": _("Trobar forgot its key to Plex. To remove it from your Plex account too, use Authorized Devices in your Plex account settings."),
        "oldDoneMembers": {
            "one": _("It also forgot this member's Plex key: {names}. They can remove Trobar from their Plex account the same way, under Authorized Devices."),
            "other": _("It also forgot these members' Plex keys: {names}. They can remove Trobar from their Plex accounts the same way, under Authorized Devices."),
        },
        "oldDoneSignedOut": _("Trobar signed out of Jellyfin."),
        "oldDoneNotSignedOut": _("Trobar forgot its key to Jellyfin, but couldn't sign out there. Remove Trobar in Jellyfin, under Dashboard › Devices."),
        "switchDoneRoon": _("Approve Trobar in Roon (Settings, Extensions) so it can read your playlists."),
        "switchSyncRunning": _("First playlist sync from {provider}: running…"),
        "switchSyncDone": {
            "one": _("First playlist sync: {n} playlist."),
            "other": _("First playlist sync: {n} playlists."),
        },
        "playlistSourceFailed": _("{provider} couldn't be synced for {user}: {reason}. Its playlists are unchanged."),
        "spotifyQuotaUsedUp": _("Spotify's quota for this app is used up"),
        "switchSyncPrimaryFailed": _("First playlist sync: {provider} couldn't list its playlists yet; the other sources synced ({n})."),
        "switchSyncFailed": _("The first playlist sync failed: {error}. Run it again from Playlists once the connection works."),
        "switchSyncNotStarted": _("The first playlist sync didn't start: another one is running. Its result appears in Playlists."),
        "switchDoneHint": _("Open Playlists to check them, or select playlists for a device again from its page."),
        "configUnsavedChange": _("Unsaved change"),
        # Profile > Account section headers.
        "profSumPassword": _("Signed in with a password"),
        # A linked account in a section's summary: "Tidal: alice".
        "profSumAccount": _("{service}: {name}"),
        "profSumOidc": _("Signed in through this installation's sign-in service"),
        "profSumStreamingNone": _("None connected"),
        "profSumScrobblersNone": _("None set up"),
        "profSumPlaysOn": {"one": _("On: {n} play so far"), "other": _("On: {n} plays so far")},
        # A state, not the action: French says "Désactivé" here and
        # "Désactiver" on the auto-fit button.
        "profSumPlaysOff": pgettext("state", "Off"),
        "profWarnTidal": _("Tidal needs reconnecting"),
        "profWarnUnreadable": _("A stored key can't be read"),
        "profWarnLastfmRefused": _("Last.fm refused your key"),
        # Administration > Users headers.
        "usersSumAccounts": {"one": _("{n} user"), "other": _("{n} users")},
        "usersSumAdmins": {"one": _("{n} admin"), "other": _("{n} admins")},
        "usersSumBreakGlassOk": _("break-glass ✓"),
        "usersWarnNoBreakGlass": _("No break-glass account"),
        "usersSumDelegations": {"one": _("{n} delegation"), "other": _("{n} delegations")},
        "usersSumNoDelegations": _("none"),
        "userManages": _("manages: {names}"),
        "userManagedBy": _("managed by: {names}"),
        "configUnsavedIn": _("Unsaved changes in: {sections}"),
        "cfgSumLibrary": _("{provider} · {state}"),
        "cfgSumRescanEvery": _("rescan every {n} h"),
        "cfgSumRescanOff": _("automatic rescan off"),
        "cfgSumPlaylistSyncEvery": _("playlist sync every {n} h"),
        "cfgSumPlaylistSyncOff": _("automatic playlist sync off"),
        "cfgSumSources": _("{n} of {total} set up"),
        "cfgSumAcoustidOn": _("AcoustID: on, with a pasted key"),
        "cfgSumAcoustidOff": _("AcoustID: not connected"),
        "cfgSumAcoustidConnected": _("AcoustID: connected"),
        "cfgSumAcoustidWaiting": _("AcoustID: waiting for approval"),
        "cfgSumAcoustidNoUserKey": _("AcoustID: no user key"),
        "cfgSumMirrorTargets": {
            "one": _("mirroring to {n} target"),
            "other": _("mirroring to {n} targets"),
        },
        "cfgSumMirrorNone": _("no mirror target"),
        "cfgSumLidarrOn": _("Lidarr connected"),
        "cfgSumLidarrOff": _("no Lidarr"),
        "cfgSumLastfmKey": _("default Last.fm key set"),
        "cfgSumLastfmNoKey": _("no default Last.fm key"),
        "cfgSumListenStandard": _("standard Last.fm and ListenBrainz servers"),
        "cfgSumListenCustom": _("custom listening-history servers"),
        "cfgSumTranscode": _("{n} transcodes at a time, priority {nice}"),
        "cfgSumTranscodeCache": _("{n} GB cache"),
        "cfgSumTranscodeNoCache": _("no cache"),
        "cfgSumJobs": _("job history kept {n} days"),
        "cfgSumSignIn": _("sign-in: {mode}"),
        "cfgWarnFieldToFix": _("A field to fix"),
        "cfgWarnWritable": _("Library mounted writable"),
        "cfgWarnProviderDown": _("Library source disconnected"),
        "cfgWarnProviderPending": _("Library source awaiting approval"),
        "cfgWarnMaDown": _("Music Assistant unreachable"),
        "cfgWarnMirrorDown": _("{target} mirror target unreachable"),
        "cfgWarnLidarrDown": _("Lidarr unreachable"),
        "cfgWarnLidarrIncomplete": _("Lidarr: profiles not chosen"),
        "cfgWarnAcoustidUserKey": _("AcoustID asks for a user key"),
        "acoustidConnect": _("Connect AcoustID…"),
        "acoustidConnectAgain": _("Connect again…"),
        "acoustidNotConnected": _("Not connected: lookups are off"),
        "acoustidWaiting": _("Waiting for your approval at acoustid.org"),
        "acoustidConnectedShipped": _("Connected on {date}, with Trobar's application key"),
        "acoustidConnectedOwn": _("Connected on {date}, with your own application key"),
        "acoustidPasted": _("Lookups on, with the user key pasted below"),
        "acoustidLegacy": _("Lookups on, with your own application key and no user key"),
        "acoustidExpires": {
            "one": _("The code expires at {time} (in {n} minute). This page updates by itself once you approve."),
            "other": _("The code expires at {time} (in {n} minutes). This page updates by itself once you approve."),
        },
        "cfgWarnBreakGlass": _("Break-glass password not set"),
        # A member's own Plex account, on Profile (plex_member.py).
        "plexMemberConnect": _("Connect your Plex account…"),
        "plexMemberNotConnected": _("Not connected"),
        "plexMemberConnectedAs": _("Connected as {account} since {date}"),
        "plexMemberPlaylistsOwned": {"one": _("{n} of your Plex playlists syncs as yours."),
                                     "other": _("{n} of your Plex playlists sync as yours.")},
        "plexMemberNoServer": _("The Plex account you allowed has no access to this household's Plex server. Sign in at plex.tv with the account the server is shared with, then connect again."),
        "plexMemberTaken": _("That Plex account is already another member's here. Sign in at plex.tv with your own account, then connect again."),
        "plexMemberHousehold": _("That is the Plex account Trobar reads the library with: its playlists are the household's. Sign in at plex.tv with your own account, then connect again."),
        "profWarnPlexEnded": _("Plex connection ended"),
        # A member confirms their own Jellyfin user, on Profile (jellyfin_member.py).
        "jellyfinMemberConfirm": _("Confirm with Quick Connect…"),
        "jellyfinMemberConfirmAgain": _("Try again…"),
        "jellyfinMemberConfirmMapped": _("Confirm it's yours…"),
        "jellyfinMemberNotConfirmed": _("Not confirmed"),
        "jellyfinMemberMapped": _("An administrator matched a Jellyfin account to you"),
        "jellyfinMemberConfirmedAs": _("Your Jellyfin account: {account}, confirmed {date}"),
        "jellyfinMemberPlaylistsOwned": {"one": _("{n} of your Jellyfin playlists syncs as yours."),
                                         "other": _("{n} of your Jellyfin playlists sync as yours.")},
        "jellyfinMemberTaken": _("That Jellyfin account is already another member's here. Approve the code while signed in as yourself."),
        "jellyfinMemberHousehold": _("That is the Jellyfin account Trobar reads the library or writes its mirror copies with: its playlists are the household's. Approve the code while signed in as yourself."),
        # #509: Lidarr-specific — the only provider config in Administration
        # with a post-pairing step (root folder + quality/metadata
        # profiles). "Connected" alone used to be shown as soon as
        # url/api_key worked, even with none of the three chosen, which put
        # Administration and the per-playlist request button in flat
        # contradiction (green here, "not set up" there). Distinct text and
        # colour (amber, not the plain green providerState.paired gets) so
        # it reads as its own state, not a variant of "done".
        "lidarrConnectedIncomplete": _("Connected — choose a root folder and profiles below"),
        # #509 item 3: the admin config form's live pre-save check — fires
        # on blur once a field group looks complete, shown next to the
        # group being tested rather than replacing that provider's own
        # (last-SAVED) status line above, since the two mean different
        # things: this one is about what's currently typed, not yet saved.
        "connectionCheckChecking": _("Checking…"),
        "connectionCheckOk": _("✓ Reachable"),
        "connectionCheckFailed": _("Could not connect — check the URL and credentials."),
        # Same message as the Flask-side abort() in _is_valid_url()'s
        # caller — kept as one string in two catalogs (Python's gettext
        # and this JS one) rather than a shared constant, matching how
        # every other message already duplicated between a save-time
        # abort() and a JS-side hint in this file is handled.
        "invalidUrlMessage": _("Enter a valid http:// or https:// URL."),
        "lastfmOk": _("Connected"),
        "lastfmError": _("Connection error"),
        # Whose Last.fm key was refused, where the person sees the refusal.
        "lastfmRefusedOwn": _("Last.fm refused your API key: since December 1st, 2026, keys need a Last.fm Pro "
                              "account. Use ListenBrainz, Koito or Maloja instead, or clear the key to use this server's."),
        # The same, when this server has no key of its own to fall back to.
        "lastfmRefusedOwnNoServer": _("Last.fm refused your API key: since December 1st, 2026, keys need a Last.fm "
                                      "Pro account. Use ListenBrainz, Koito or Maloja instead."),
        "lastfmRefusedServer": _("Last.fm refused this server's API key: since December 1st, 2026, keys need a Last.fm "
                                 "Pro account. Ask your admin, or use ListenBrainz, Koito or Maloja instead."),
        "lastfmFallback": _("Your Last.fm key was refused, so this server's key is used."),
        "selectAlbums": {"one": _("Select {n} album"), "other": _("Select {n} albums")},
        "sortByName": _("Sort: name"),
        "sortByAlbumCount": _("Sort: album count"),
        "scanning": _("Scanning…"),
        "rescan": _("Rescan"),
        "confirmFullRescan": _("A full rescan re-reads every file and can take a while. Continue?"),
        "artistCount": {"one": _("{n} artist"), "other": _("{n} artists")},
        "albumCount": {"one": _("{n} album"), "other": _("{n} albums")},
        "reissuedSuffix": _("reissued {y}"),
        "listView": _("List view"),
        "coverView": _("Cover view"),
        "trackCount": {"one": _("{n} track"), "other": _("{n} tracks")},
        "discLabel": _("Disc {n}"),
        "appearsOnCount": _("appears on {n}"),
        "appearsOnHint": _("Albums by other artists with {artist} on them. Selecting one syncs only {artist}'s tracks on it."),
        "appearsOnLabel": _("{artist} on {album}"),
        "appearsOnRow": {"one": _("{count} of {n} track"), "other": _("{count} of {n} tracks")},
        "wholeAlbumRow": {"one": _("whole album, {n} track"), "other": _("whole album, {n} tracks")},
        "selectedBy": _("Selected by {name}"),
        "confirmRemoveFromDevice": {
            "one": _("Remove {item} from {device}? Its {n} track is deleted from {device} at its next sync, unless another selection still needs it."),
            "other": _("Remove {item} from {device}? Its {n} tracks are deleted from {device} at its next sync, unless another selection still needs them.")},
        "confirmRemoveFromDeviceSize": {
            "one": _("Remove {item} from {device}? Its {n} track ({size}) is deleted from {device} at its next sync."),
            "other": _("Remove {item} from {device}? Its {n} tracks ({size}) are deleted from {device} at its next sync.")},
        "syncFreeOnDevice": _("{gb} GB free on the device"),
        "syncSizeMB": _("{n} MB"),
        "syncGroupAlbums": _("Albums"),
        "syncGroupArtists": _("Artists"),
        "syncGroupPlaylists": _("Playlists"),
        "syncGroupTracks": _("Tracks"),
        "syncGroupAutofill": _("Auto-fill"),
        "syncGoneItem": _("(no longer in the library)"),
        "syncTracksAndSize": {"one": _("{n} track · {size}"), "other": _("{n} tracks · {size}")},
        "syncOnDevice": _("on the device"),
        "syncTracksToGo": {"one": _("{n} track to go"), "other": _("{n} tracks to go")},
        "syncSelectedBy": _("selected by {name}"),
        "syncNothingYet": _("Nothing goes to this device yet."),
        "syncNotSentYet": _("not sent yet: in the basket"),
        "syncAutofitMeta": {"one": _("{n} track · up to {pct}%"), "other": _("{n} tracks · up to {pct}%")},
        "syncAutofillNote": _("set on the device's card"),
        "matrixAddFailed": _("Couldn't add {item} to {device}: {error}. Nothing changed."),
        "matrixRemoveFailed": _("Couldn't remove {item} from {device}: {error}"),
        "matrixForgetFailed": _("Couldn't forget {item}: {error}"),
        "libraryDuration": _("{duration} of music"),
        # #187: "%" kept clear of a following letter so Babel doesn't misread it
        # as a printf conversion (e.g. "% of" → %o), which breaks .po compilation.
        "libraryFormatShare": _("tracks {tracks}%, storage {storage}%"),
        "durationDaysHours": _("{days} days, {hours} hours"),
        "durationHours": _("{hours} hours"),
        "syncing": _("Syncing…"),
        "refreshPlaylists": _("Refresh playlists"),
        # Playlists made in Trobar: created, filled from the Library, edited.
        "newPlaylist": _("New playlist"),
        # The Playlists sort's direction arrow, for screen readers and on hover.
        "sortAscending": _("Ascending"),
        "sortDescending": _("Descending"),
        "newPlaylistEllipsis": _("New playlist…"),
        "editPlaylist": _("Edit"),
        "playlistName": _("Playlist name"),
        "playlistSourceTrobar": _("Made in Trobar"),
        "playlistSourceDevice": _("Made on a device"),
        "deletePlaylist": _("Delete…"),
        "playlistEditorDone": _("Done"),
        "playlistEditorHint": _("Drag a track by its handle, or use the arrows. Add tracks from the Library with “Add to playlist…”."),
        "playlistEditorEmpty": _("No tracks yet. Add some from the Library with “Add to playlist…”."),
        "moveTrackUp": _("Move {title} up"),
        "moveTrackDown": _("Move {title} down"),
        "removeTrack": _("Remove {title}"),
        # #287: plain words for what a delete does, for every playlist delete.
        "confirmDeletePlaylist": _("Delete the playlist “{title}”? Devices it was synced to remove it at their next sync, except devices set to keep their content. Copies Trobar made of it on other music servers or in the playlist folder are deleted too. The songs stay in your library."),
        "playlistActions": _("Actions"),
        "playlistActionsFor": _("Actions for “{title}”"),
        "playlistEditFailed": _("The playlist couldn't be saved."),
        "playChoiceFailed": _("What the watch plays couldn't be saved."),
        "notInLibrary": _("not in the library"),
        "addToPlaylist": _("Add to playlist…"),
        "addAlbumTo": {"one": _("Add the {n} track to"), "other": _("Add the {n} tracks to")},
        "addTrackToPlaylist": _("+ Playlist"),
        "addTrackTo": _("Add this track to"),
        "addTrackToPlaylistLabel": _("Add “{title}” to a playlist"),
        "addedToPlaylist": {"one": _("Added {n} track to “{title}”."),
                            "other": _("Added {n} tracks to “{title}”.")},
        # Uploading a .m3u/.m3u8 as a playlist, and downloading any playlist
        # as one.
        "uploadPlaylist": _("Upload playlist…"),
        "playlistUploaded": {"one": _("“{title}” uploaded: {matched} of {n} track matched."),
                             "other": _("“{title}” uploaded: {matched} of {n} tracks matched.")},
        "playlistUploadReplaced": {"one": _("“{title}” replaced: {matched} of {n} track matched."),
                                   "other": _("“{title}” replaced: {matched} of {n} tracks matched.")},
        "playlistUploadUnmatched": {"one": _("The {n} other is in its unresolved list."),
                                    "other": _("The {n} others are in its unresolved list.")},
        "playlistUploadNoneMatched": _("They are all in its unresolved list."),
        "playlistUploadFailed": _("The upload failed."),
        "playlistSourceUpload": _("Uploaded file"),
        "historySourceDevices": _("My devices"),
        "credentialSaved": _("Saved, encrypted"),
        "lastfmConnectedAs": _("Connected as {name}"),
        "credentialUnreadable": _("This can't be read any more: enter it again."),
        "playSendMalojaUrl": _("Add your Maloja URL in Scrobbler accounts."),
        "playSendMalojaKey": _("Add your Maloja API key in Scrobbler accounts."),
        "playSendLbUser": _("Add your ListenBrainz username in Scrobbler accounts."),
        "playSendLbToken": _("Add your ListenBrainz user token in Scrobbler accounts."),
        "playSendLfmApp": _("An admin needs to set up Last.fm first."),
        "playSendLfmConnect": _("Connect Last.fm in Scrobbler accounts."),
        "playSendUnreadable": _("Enter it again in Scrobbler accounts."),
        "playSendRefused": _("It refused the credential: check it in Scrobbler accounts."),
        "playSendUnreachable": _("It didn't answer. Plays go when it's back, with the next ones."),
        "playSendFromPhones": _("Phones send it themselves; plays from other devices go through this server"),
        "playSendPhonesOnly": _("Only from your phones while plays aren't kept"),
        "playSendServerOnlyKeepOff": _("Only through this server: nothing goes while plays aren't kept"),
        "playSendMalojaNoHttps": _("Through this server: phones send only to an https address"),
        "phoneCopyLine": _("{name} · {services} · copied {when}"),
        "playSendRejected": {"one": _("It rejected {n} play, which won't be sent."),
                             "other": _("It rejected {n} plays, which won't be sent.")},
        "devicePlaysNone": _("No plays stored."),
        "devicePlaysStored": {"one": _("{n} play stored."), "other": _("{n} plays stored.")},
        "devicePlaysDeleteTitle": {"one": _("Delete {n} play?"), "other": _("Delete {n} plays?")},
        "newRulePlaylist": _("New rule playlist…"),
        "editRule": _("Edit rule…"),
        "playlistSourceRule": _("Rule playlist"),
        "ruleNewTitle": _("New rule playlist"),
        "ruleEditTitle": _("Edit rule playlist"),
        "ruleFieldLabel": _("Field"),
        "ruleTestLabel": _("Test"),
        "ruleValueLabel": _("Value"),
        "ruleValueToLabel": _("To"),
        "ruleMatchLabel": _("All or any"),
        "ruleAll": _("all"),
        "ruleAny": _("any"),
        "ruleYes": _("yes"),
        "ruleNo": _("no"),
        "ruleAnd": _("and"),
        "ruleMinutes": _("min"),
        "ruleDays": _("days"),
        "ruleRemove": _("Remove this condition"),
        "ruleRemoveGroup": _("Remove this group"),
        "ruleAddCondition": _("+ Add a condition"),
        "ruleAddGroup": _("+ Add a group"),
        "ruleNoLimit": _("no limit"),
        "ruleCreate": _("Create"),
        "ruleSave": _("Save"),
        "ruleFillFrom": _("Fill from"),
        "ruleFromLibrary": _("My library"),
        "ruleFromHistory": _("My listening history"),
        "ruleHistoryNoAccount": _("No listening history account yet"),
        "ruleHistoryNoAccountHint": _("Add your Last.fm or ListenBrainz username, or your Maloja or Koito URL, on your Profile, and this playlist can fill itself from what you play."),
        "ruleHistoryOpenProfile": _("Open my Profile"),
        "ruleMostPlayed": _("Most played"),
        "ruleMostPlayedBody": _("The tracks I played most in the last"),
        "ruleForgotten": _("Forgotten favourites"),
        "ruleForgottenBody": _("Tracks I played before, and not once in the last"),
        "ruleWindowLabel": _("Period"),
        "ruleWindow30": _("30 days"),
        "ruleWindow90": _("90 days"),
        "ruleWindow180": _("6 months"),
        "ruleWindow365": _("a year"),
        "ruleOrderMostPlayed": _("Order: most played first"),
        "ruleSourcesOne": _("From your {source} account on your Profile. Tracks not in the library are left out."),
        "ruleSourcesMany": _("From your {sources} and {last} accounts on your Profile. A track scrobbled to more than one counts once, with the higher count. Tracks not in the library are left out."),
        "ruleHistoryAddAccount": _("Add an account to see what this would hold."),
        "ruleHistoryDown": _("A listening history service didn't answer, so nothing can be counted right now."),
        "ruleHistoryDownHint": _("Try again in a moment. A saved playlist keeps its tracks until it answers."),
        "ruleHistoryTooMuch": _("Last.fm has more plays in this period than Trobar can count."),
        "ruleHistoryTooMuchHint": _("Pick a shorter period. A saved playlist keeps its tracks meanwhile."),
        "ruleHistoryNoMatchHint": _("None of the tracks played in this period is in the library."),
        "ruleKeepsPlayed": _("{n} played tracks are in the library; the limit keeps the most played."),
        "ruleNotOnDevice": _("Played lately, not yet on a device"),
        "ruleNotOnDeviceOn": _("that aren't on"),
        "ruleNotOnDeviceNote": _("Anything an album, an artist or another playlist already puts on it is left out. What this playlist puts there stays while it is in the period."),
        "ruleNotOnDeviceNeedsDevice": _("Needs a device of yours: pair a phone or player first."),
        "ruleDeviceLabel": _("Device"),
        "rulePickDevice": _("Pick a device"),
        "ruleNoDevice": _("no device"),
        "ruleDeviceGone": _("The device this playlist was for has been removed. Pick another one; until then the playlist keeps its tracks."),
        "ruleHistoryPickDevice": _("Pick a device to see what this would hold."),
        "ruleNotOnName": _("Not yet on {device}"),
        "ruleFieldYear": _("Year"),
        "ruleFieldFormat": _("File type"),
        "ruleFieldLossless": _("Lossless"),
        "ruleFieldAdded": _("Added"),
        "ruleFieldArtist": _("Artist"),
        "ruleFieldAlbum": _("Album"),
        "ruleFieldLength": _("Length"),
        "ruleOpBetween": _("between"),
        "ruleOpIs": _("is"),
        "ruleOpFrom": _("from"),
        "ruleOpUntil": _("until"),
        "ruleOpOneOf": _("is one of"),
        "ruleOpSince": _("since"),
        "ruleOpInLast": _("in the last"),
        "ruleOpContains": _("contains"),
        "ruleOpAtLeast": _("at least"),
        "ruleOpAtMost": _("at most"),
        "ruleFinish": _("Finish the conditions to see how many tracks match."),
        "ruleInvalid": _("One of the values in this rule can't be used."),
        "ruleNoMatch": _("No tracks match this rule yet."),
        "ruleNoMatchHint": _("You can still save it: it fills when matching tracks are scanned."),
        "ruleKeepsAdded": _("{n} match; the limit keeps the most recently added."),
        "ruleKeepsArtist": _("{n} match; the limit keeps the first by artist."),
        "ruleKeepsRandom": _("{n} match; the limit keeps a shuffled selection."),
        "ruleWouldHold": {"one": _("Would hold {n} track"), "other": _("Would hold {n} tracks")},
        "downloadPlaylist": _("Download…"),
        "downloadPlaylistM3u8": _("Download .m3u8"),
        "downloadIncludeUnmatched": _("Include unmatched entries, as comments"),
        "dismiss": _("Dismiss"),
        # #411: shown only while the hide-zero-match filter is on, so a
        # filtered-down list doesn't just look short.
        "playlistsShownCount": _("{shown} of {total} shown"),
        "playlistAvailability": _("{matched}/{total} tracks available locally ({pct}%)"),
        # Public-playlist URL subscriptions. The two "nothing matched"
        # strings are separate on purpose: a playlist that fetched fine and
        # matched nothing is a different problem from one we could not
        # fetch, and the pasted URL looks identical in both cases.
        "subscriptionAddFailed": _("Couldn't add that playlist."),
        "subscriptionUnavailable": _("Unavailable — deleted, made private, or the link is wrong."),
        # Source health (source_health.py): the list on Status, and the
        # notifications' names for a source.
        "sourceAccountFor": _("{provider} for {account}"),
        "sourceHealthHint": _("Every place a playlist sync reads from, and how its runs have gone. A source that fails {runs} runs in a row, for at least {hours} hours, is in the admins' notifications until it recovers."),
        "sourceHealthLibrary": _("Library source"),
        "sourceHealthOwnListing": _("{user} (own listing)"),
        "sourceHealthSynced": _("synced {when}"),
        "sourceHealthDetail": {
            "one": _("since {since} · {n} run · {reason}"),
            "other": _("since {since} · {n} runs · {reason}"),
        },
        "sourceHealthWillAlert": _("alerts after {runs} runs and {hours} hours"),
        # Slow saves (write_lock_guard.py), on Status: each kind of job by name.
        "slowSavesNone": _("None since {since}."),
        "slowSavesLine": _("{kind}: {n} since {since}, the longest {longest} s"),
        "slowSavesUnsaved": _("{kind}: the run of {when} couldn't be saved, after several tries. The next one starts again."),
        "saveKind_library_scan": _("Library scan"),
        "saveKind_playlist_sync": _("Playlist sync"),
        "saveKind_fingerprint_backfill": _("Fingerprinting the library"),
        "saveKind_provenance_library_fingerprints": _("Fingerprints to recognise device files"),
        "saveKind_provenance_device_fingerprints": _("Fingerprints of a device's tracks"),
        "saveKind_provenance_rematch": _("Recognising a device's files"),
        "saveKind_musicbrainz_album_lookup": _("Album lookup on MusicBrainz"),
        "saveKind_lidarr_requests": _("Requests to Lidarr"),
        "saveKind_mbid_backfill": _("Reading MusicBrainz track ids"),
        "saveKind_artist_mbid_backfill": _("Reading MusicBrainz artist ids"),
        "saveKind_disc_total_backfill": _("Reading disc counts"),
        "saveKind_play_forward": _("Sending plays to listening services"),
        "saveKind_spotify_forget": _("Deleting Spotify data after a disconnection"),
        "saveKind_request": _("Changes made in Trobar or its apps"),
        "saveKind_other": _("Other"),
        # Music Assistant streaming accounts given to a member (Administration).
        "maAccountPlaylists": {
            "one": _("{n} playlist"),
            "other": _("{n} playlists"),
        },
        "maAccountBelongsTo": _("Who {account} belongs to"),
        "maPendingHeadline": {
            "one": _("{account} → {user}: {n} playlist becomes private to {user}."),
            "other": _("{account} → {user}: {n} playlists become private to {user}."),
        },
        "maPendingNoSelections": _("No other member has them on a device. {user} can share any of them again from its row."),
        "maPendingRevoked": {
            "one": _("{n} device selection by other members ({who}) is removed at the next sync, as when an owner stops sharing. {user} can share any of them again from its row."),
            "other": _("{n} device selections by other members ({who}) are removed at the next sync, as when an owner stops sharing. {user} can share any of them again from its row."),
        },
        "subscriptionFetchFailed": _("Couldn't reach YouTube Music. Nothing already imported was changed."),
        "subscriptionFetchFailedSpotify": _("Couldn't read this playlist from Spotify. Nothing already imported was changed."),
        "subscriptionFetchFailedTidal": _("Couldn't read this playlist from Tidal. Nothing already imported was changed."),
        # Spotify's embed page lists a playlist's first 100 tracks and gives
        # no total, so a playlist at the limit may be longer. Said on the row
        # so the missing tail doesn't read as tracks that failed to match.
        "subscriptionAtLimit": _("Spotify shares only the first {limit} tracks of a playlist, so this one may be longer."),
        "subscriptionNoMatches": _("Fetched, but none of its tracks are in your library."),
        "subscriptionMatchCount": _("{matched} of {total} tracks in your library"),
        "subscriptionRemoveConfirm": _("Remove \"{title}\" and the playlist it created?"),
        "sending": _("Sending…"),
        "chooseImage": _("Choose an image"),
        "saving": _("Saving…"),
        "disconnect": _("Disconnect"),
        "tidalConnectedAs": _("Connected as {name}"),
        # The header's notification bell and its list (notifications.py).
        "notifTitle": _("Notifications"),
        "notifDismiss": _("Dismiss"),
        "notifBell": {"one": _("{n} notification"), "other": _("{n} notifications")},
        "notifYours": _("For you"),
        "notifEveryone": _("For everyone on this server"),
        "notifSourceFailing": _("A playlist source keeps failing"),
        "notifSourceFailingMine": _("Your {provider} playlists keep failing to sync"),
        "notifSourceFailingDetail": _("Failed {n} runs in a row, since {since}"),
        "notifReconnect": _("{service} needs reconnecting"),
        "notifReconnectSharing": _("Sharing playlists needs a new permission from Tidal."),
        "notifReconnectRejected": _("It refused Trobar's access, so its playlists stopped syncing. Connect it again on your Profile."),
        "notifTidalInvite": _("{owner} shares a Tidal playlist with you"),
        "notifTidalInviteDetail": _("“{title}”: accept or decline it on your Profile."),
        "notifDeviceReview": {"one": _("{n} entry on {device} waits for review"),
                              "other": _("{n} entries on {device} wait for review")},
        "notifLastfmRefused": _("Last.fm refuses your API key"),
        "notifLastfmRefusedDetail": _("Reading play history with your own key needs Last.fm Pro."),
        "notifLastfmServerRefused": _("Last.fm refuses this server's API key"),
        "notifLastfmServerRefusedMember": _("An administrator needs to change it, or you can add your own key."),
        "notifLastfmServerRefusedDetail": _("Members without a key of their own get no play history from Last.fm."),
        "notifKoitoGated": _("Koito asks for a sign-in"),
        "notifKoitoGatedDetail": _("Add a Koito API key on your Profile."),
        "notifKeyRefused": _("{service} refuses your API key"),
        "notifKeyRefusedDetail": _("Change the key on your Profile."),
        "notifUnreachable": _("{service} doesn't answer"),
        "notifUnreachableDetail": _("Trobar can't read your play history from it."),
        "notifSourceDown": _("The library source isn't connected"),
        "notifSourceDownDetail": _("{provider}: pair it again under Administration."),
        "notifSourcePending": _("The library source waits for approval"),
        "notifSourcePendingDetail": _("{provider}: approve Trobar's extension there."),
        "notifTargetDown": _("{service} isn't connected"),
        "notifTargetDownDetail": _("Check its address and key under Administration."),
        "notifAcoustid": _("AcoustID refuses the key"),
        "notifAcoustidApp": _("AcoustID refuses the application key"),
        "notifAcoustidUser": _("AcoustID refuses the user key"),
        "notifAcoustidNoUser": _("AcoustID asks you to connect"),
        "notifAcoustidDetail": _("Tracks stay unchecked until the key is fixed."),
        "notifAcoustidNoUserDetail": _("Since 1 January AcoustID answers only lookups that carry a connected account's key. Tracks stay unchecked until you connect."),
        "notifAcoustidEnded": _("AcoustID connection ended"),
        "notifAcoustidEndedDetail": _("It was disconnected at acoustid.org, or the key went unused for a year. Connect again to keep AcoustID lookups going."),
        "notifJobFailed": _("A background task failed"),
        "notifJobStuck": _("A background task seems stuck"),
        "notifJobStuckDetail": _("{job}: no progress for {n} minutes"),
        "notifSpotifyMirrorsStopped": {"one": _("Mirroring stopped for {n} Spotify playlist"),
                                       "other": _("Mirroring stopped for {n} Spotify playlists")},
        "notifSpotifyMirrorsStoppedDetail": _("Spotify's terms allow copying only the playlists you made to another service. Mirrors of playlists you follow were switched off and their copies deleted."),
        "notifSpotifyLinksRemoved": {"one": _("{n} Spotify playlist link was removed"),
                                     "other": _("{n} Spotify playlist links were removed")},
        "notifSpotifyLinksRemovedDetail": _("This server has a Spotify app, so Spotify's developer terms apply, and they don't allow reading playlists from their links. Their playlists went too, from your devices and mirrors as well. Connect your Spotify account on Profile instead."),
        "notifSharedByDefault": {"one": _("{n} of your playlists is visible to the other accounts"),
                                 "other": _("{n} of your playlists are visible to the other accounts")},
        "notifSharedByDefaultDetail": _("Older versions of Trobar shared playlists by default. Check which ones you want to share."),
        "notifBreakGlass": _("No way back in if sign-in fails"),
        "notifBreakGlassDetail": _("Set a password for an administrator account."),
        # The header's avatar button, and its count of Tidal invitations.
        "profileButton": _("Profile"),
        "invitationsWaiting": {"one": _("{n} invitation waiting"), "other": _("{n} invitations waiting")},
        # Tidal playlist shares (Playlists → Share with…, and Profile).
        "tidalShareTitle": _("Share “{title}”"),
        "tidalShareLinked": _("Tidal linked"),
        "tidalShareMustReconnect": _("needs to reconnect Tidal"),
        "tidalShareRecipientReconnect": _("{name} has to reconnect Tidal before the copy can appear. The invitation waits, and the copy follows once they do."),
        "tidalShareSendInvitation": _("Send invitation"),
        "tidalShareNow": _("Share now"),
        "tidalShareInvited": _("Invitation sent to {name}. They answer it on their Profile."),
        "tidalShareSharedNow": _("Shared with {name}. The copy appears in their Tidal account at the next playlist sync."),
        "tidalSharePending": _("Waiting for an answer"),
        "tidalShareNewInvitation": _("New invitation"),
        "tidalShareSyncing": _("Syncing"),
        "tidalShareNeedsAttention": _("Needs attention"),
        "tidalShareEnded": _("Ended"),
        "tidalShareWith": _("with {name}"),
        "tidalShareFrom": _("From {name}"),
        "tidalShareOneWayShort": _("one-way"),
        "tidalShareTwoWayShort": _("two-way"),
        "tidalShareTracks": {"one": _("{n} track"), "other": _("{n} tracks")},
        "tidalShareInvitedWhen": _("invited {time}"),
        "tidalShareEndedWhen": _("ended {time}"),
        "tidalShareSyncedWhen": _("last synced {time}"),
        "tidalShareNotSyncedYet": _("not synced yet"),
        "tidalShareInviteOneWay": _("If you accept, Trobar creates “{title}” in your Tidal account and keeps it the same as {name}'s on each playlist sync. Changes you make to it are replaced; rename it if you like, the name stays yours."),
        "tidalShareInviteTwoWay": _("If you accept, Trobar creates “{title}” in your Tidal account and keeps it in step with {name}'s on each playlist sync, both ways: what either of you adds or removes reaches the other."),
        "tidalShareUnavailableYou": {"one": _("{n} track isn't available in your region, so your copy doesn't have it."), "other": _("{n} tracks aren't available in your region, so your copy doesn't have them.")},
        "tidalShareStopKeeps": _("Stopping keeps your copy as your own playlist, and {name}'s as theirs."),
        "tidalShareTwoWayFor": _("Two-way: {name}'s changes come back to your playlist"),
        "tidalShareDeleteQueued": _("Your original will be deleted at the next playlist sync, once Trobar has checked {name}'s copy still has every track."),
        "tidalShareDeleteTitle": _("Delete your original “{title}”?"),
        "tidalShareDeleteCopyStays": _("{name}'s copy stays in their Tidal account as their own playlist. Yours is deleted from your Tidal account at the next playlist sync."),
        "tidalShareErrNotLinked": _("Waiting for Tidal to be linked on both sides, yours and {name}'s."),
        "tidalShareErrReconnect": _("Waiting for a Tidal reconnect before anything can be written."),
        "tidalShareErrSourceDeleted": _("The original playlist was deleted in Tidal, so the share ended."),
        "tidalShareErrCopyDeleted": _("The copy was deleted in Tidal, so the share ended."),
        "tidalShareErrNotOwned": _("Two-way needs a playlist you own in Tidal; you only follow this one. Nothing is written until you switch it to one-way."),
        "tidalShareErrNotOwnedRecipient": _("Paused: two-way needs a playlist {name} owns in Tidal, and they only follow this one."),
        "tidalShareErrRetry": _("The last sync didn't come out as expected. Trobar tries again at the next one."),
        "tidalShareKeptLacks": _("Your original was kept: {name}'s copy lacks some of its tracks (by position in your playlist: {positions}). Remove those from your playlist in Tidal and ask again, or keep the original."),
        "tidalShareKeptCopyMissing": _("Your original was kept: {name}'s copy no longer exists in Tidal."),
        "tidalShareKeptNotOwned": _("Your original was kept: you only follow that playlist in Tidal, so it isn't yours to delete."),
        "tidalShareKeptStillShared": _("Your original was kept: it's still shared with someone else."),
        "spotifyConnectedAs": _("Connected as {name}"),
        # How long a Spotify link lasts (spotify_expiry.py): 6 months from
        # when it was made, then 5 days before its playlists are deleted.
        "spotifyNotConnected": _("Not connected"),
        "spotifyLinkedOn": _("Connected on {date}. Spotify ends every connection after 6 months, so Trobar asks "
                             "you to reconnect before {expires}."),
        "spotifyExpiring": {
            "one": _("Spotify ends this connection on {date}, in {n} day: it lasts 6 months, and only connecting "
                     "again starts a new 6 months. Reconnect now and nothing stops syncing."),
            "other": _("Spotify ends this connection on {date}, in {n} days: it lasts 6 months, and only connecting "
                       "again starts a new 6 months. Reconnect now and nothing stops syncing."),
        },
        "spotifyNoDate": _("Spotify ends every connection 6 months after it was made, and this one was made before "
                           "Trobar kept the date, so Trobar can't warn you in time. Reconnect once to start a new "
                           "6 months that Trobar can count."),
        "spotifyEndedExpired": _("Spotify ended the connection on {date}: connections last 6 months."),
        "spotifyEndedRefused": _("Trobar lost access to your Spotify account on {date}: the connection was removed "
                                 "from your Spotify account, Spotify ended it, or this server can no longer read it."),
        "spotifyEndedAppRefused": _("Spotify refused this server's Spotify app on {date}, so your Spotify connection "
                                    "can't be used until an admin checks the app's details."),
        "spotifyEndedNoApp": _("This server no longer has a Spotify app set up, so your Spotify connection can't "
                               "be used."),
        "spotifyEndedDelete": {
            "one": _("Your {n} Spotify playlist stopped syncing, and Trobar deletes it here on {date} unless you "
                     "reconnect. Copies you keep stay."),
            "other": _("Your {n} Spotify playlists stopped syncing, and Trobar deletes them here on {date} unless "
                       "you reconnect. Copies you keep stay."),
        },
        "spotifyEndedDeleteNoApp": {
            "one": _("Trobar deletes your {n} Spotify playlist here on {date} unless an admin sets the app up "
                     "again. Copies you keep stay."),
            "other": _("Trobar deletes your {n} Spotify playlists here on {date} unless an admin sets the app up "
                       "again. Copies you keep stay."),
        },
        "spotifyEndedNone": _("Connect again to sync your Spotify playlists."),
        "spotifyReconnect": _("Reconnect Spotify"),
        "profSumSpotifyEnded": _("Spotify: connection ended"),
        "profWarnSpotifyEnded": _("Spotify connection ended"),
        "profWarnSpotifyExpiring": _("Spotify: reconnect by {date}"),
        "profWarnSpotifyNoDate": _("Spotify: reconnect once"),
        "notifSpotifyEnded": _("Spotify connection ended"),
        "notifSpotifyEndedDetail": _("Trobar deletes your Spotify playlists here on {date} unless you reconnect. "
                                     "Keep a copy of your own first on your Profile."),
        "notifSpotifyEndedNoAppDetail": _("This server no longer has a Spotify app set up. Trobar deletes your "
                                          "Spotify playlists here on {date} unless an admin sets it up again."),
        "notifSpotifyEndedAppRefusedDetail": _("Spotify refused this server's Spotify app. Trobar deletes your "
                                               "Spotify playlists here on {date} unless an admin fixes the app's "
                                               "details."),
        "notifSpotifyExpiring": _("Reconnect Spotify by {date}"),
        "notifSpotifyExpiringDetail": _("Spotify ends every connection after 6 months. Reconnecting starts a new "
                                        "6 months."),
        "notifSpotifyNoDate": _("Reconnect Spotify once"),
        "notifSpotifyNoDateDetail": _("It was connected before Trobar kept the date, so Trobar can't warn you "
                                      "before Spotify ends it."),
        # Keep a copy (spotify_keep.py): a member's own Spotify playlists
        # kept as playlists of their own, before or at Disconnect.
        "spotifyKeepOneTitle": _("Keep a copy of \u201c{title}\u201d?"),
        "spotifyKeepOneBody": {
            "one": _("Trobar makes a playlist of your own, \u201c{title}\u201d, from this Spotify playlist's "
                     "{n} track. It keeps no Spotify ids, covers or links, and Spotify's changes no longer "
                     "reach it. The Spotify playlist itself goes on syncing until you disconnect."),
            "other": _("Trobar makes a playlist of your own, \u201c{title}\u201d, from this Spotify playlist's "
                       "{n} tracks. It keeps no Spotify ids, covers or links, and Spotify's changes no longer "
                       "reach it. The Spotify playlist itself goes on syncing until you disconnect."),
        },
        "spotifyKeepAllTitle": _("Keep copies of my playlists?"),
        "spotifyKeepAllBody": {
            "one": _("Trobar makes a playlist of your own from the {n} Spotify playlist you made, with no "
                     "Spotify ids, covers or links. Spotify's changes no longer reach the copy, and the "
                     "Spotify playlist goes on syncing until you disconnect."),
            "other": _("Trobar makes a playlist of your own from each of the {n} Spotify playlists you made, "
                       "with no Spotify ids, covers or links. Spotify's changes no longer reach the copies, "
                       "and the Spotify playlists go on syncing until you disconnect."),
        },
        "spotifyKeepFollowed": {
            "one": _("The {n} playlist you follow but didn't make isn't copied: it isn't yours to keep."),
            "other": _("The {n} playlists you follow but didn't make aren't copied: they aren't yours to keep."),
        },
        "spotifyKeepUnknown": {
            "one": _("Trobar hasn't yet read who made {n} of your Spotify playlists, so it can't be kept "
                     "until the next playlist sync."),
            "other": _("Trobar hasn't yet read who made {n} of your Spotify playlists, so they can't be kept "
                       "until the next playlist sync."),
        },
        # A playlist kept as a copy earlier (spotify_keep.kept_copy_id) isn't
        # kept again, at Keep copies of my playlists or at Disconnect.
        "spotifyKeepAlreadyKept": {
            "one": _("You already kept a copy of {n} of your playlists: that copy stays, and the "
                     "playlist isn't copied again."),
            "other": _("You already kept copies of {n} of your playlists: those copies stay, and those "
                       "playlists aren't copied again."),
        },
        "spotifyKeepMissingLegend": {
            "one": _("The {n} track not in your library"),
            "other": _("The {n} tracks not in your library"),
        },
        "spotifyKeepFound": {
            "one": _("The copy holds the {n} track found in your library."),
            "other": _("The copy holds the {n} tracks found in your library."),
        },
        "spotifyKeepFoundAll": _("The copies hold only the tracks found in your library."),
        "spotifyKeepOneConfirm": _("Keep a copy"),
        "spotifyKeepAllConfirm": {"one": _("Keep {n} copy"), "other": _("Keep {n} copies")},
        "spotifyKept": {"one": _("Kept {n} copy in your playlists."), "other": _("Kept {n} copies in your playlists.")},
        "spotifyDisconnectKeep": {
            "one": _("Keep a copy of my own playlist ({n})"),
            "other": _("Keep copies of my own playlists ({n})"),
        },
        "spotifyDisconnectFollowed": {
            "one": _("The {n} playlist you follow but didn't make is deleted: it isn't yours to keep."),
            "other": _("The {n} playlists you follow but didn't make are deleted: they aren't yours to keep."),
        },
        "spotifyDisconnectDeleteAll": {
            "one": _("Your {n} Spotify playlist goes, from here, your devices and your mirrors."),
            "other": _("All {n} Spotify playlists go, from here, your devices and your mirrors."),
        },
        # Administration, under the Spotify credentials and in the dialog
        # that confirms saving them: what an install with a Spotify app
        # removes.
        "spotifyLinksWillGo": {
            "one": _("Saving both credentials removes {n} Spotify playlist link that members added."),
            "other": _("Saving both credentials removes {n} Spotify playlist links that members added."),
        },
        "spotifyLinksPlaylistsGo": {
            "one": _("{n} playlist made from Spotify links goes too, with its copies on devices and its mirrors."),
            "other": _("{n} playlists made from Spotify links go too, with their copies on devices and their mirrors."),
        },
        "spotifyLinksWhy": _("With a Spotify app, Spotify's developer terms apply, and they don't allow reading playlists from their links. This can't be undone."),
        "unknownTracksNote": _("{count} on device, not in library"),
        "unknownTrackNamed": _("On device, not in library: {file}"),
        "unknownTracksReviewHint": _("Review these tracks"),
        "unknownTracksReviewTitle": _("On device, not in your library"),
        "unknownTracksReviewHelp": _(
            "These are on the device but match no track in your library — added "
            "outside Trobar, or kept after a library change. Adopt to acknowledge "
            "one as device-owned: the server records it and leaves it alone (it "
            "isn't added to your library)."),
        "unknownTrackAdopt": _("Adopt"),
        "unknownTrackAdopted": _("Adopted"),
        "unknownTracksAdoptAll": _("Adopt all"),
        "unknownTracksError": _("Couldn't load or save — try again."),
        "goneTracksNote": _("{count} no longer on the server"),
        "goneTracksReviewHint": _("See which tracks"),
        "goneTracksReviewTitle": _("No longer on the server"),
        "goneTracksHelp": _(
            "Their files left your library. This device keeps its copies, and they "
            "still play, until someone decides on the device itself, in the Trobar "
            "app: keep them as the device's own, or delete them."),
        "goneTracksHelpWatch": _(
            "Their files left your library. This watch keeps its copies: its app "
            "can't ask about them yet. They stay until they come back to the "
            "library, or until they are unselected for it."),
        "goneTracksError": _("Couldn't load — try again."),
        "unresolvedTracksNote": _("{count} not matched locally"),
        "unresolvedTracksReviewHint": _("Review these tracks"),
        "unresolvedTracksReviewTitle": _("Not matched to your library"),
        "unresolvedTracksReviewHelp": _(
            "These tracks in this playlist don't match anything in your library — "
            "streamed but never downloaded, a spelling mismatch, or genuinely "
            "missing. Exclude to acknowledge one as expected: it stops being "
            "flagged here (this doesn't change what syncs to a device)."),
        "unresolvedTrackExclude": _("Exclude"),
        "unresolvedTrackExcluded": _("Excluded"),
        "unresolvedTracksExcludeAll": _("Exclude all"),
        # A playlist made on a device: a match from the file name is only
        # a suggestion until accepted.
        "guessesHelp": _("Matched only by the file's name on the card. Not sent to a device or a mirror until you accept it."),
        "guessedFromFileName": _("Guessed from the file name: {artist} – {title}"),
        "acceptGuess": _("Accept"),
        "acceptGuessLabel": _("Accept {artist} – {title}"),
        "excludeGuessLabel": _("Exclude {artist} – {title}"),
        "guessAccepted": _("Accepted: matched from now on"),
        "guessUndo": _("Undo"),
        "unresolvedTracksError": _("Couldn't load or save — try again."),
        # After an album the source didn't give, found in MusicBrainz instead.
        "unresolvedAlbumInferred": _("{album} (from MusicBrainz)"),
        # #507: the four per-sink mirror buttons collapsed into one button
        # that opens a picker — these three are the picker's own generic
        # strings; the per-sink to/on/off/hint strings below are unchanged
        # and now render as picker rows instead of buttons on the row.
        "mirrorPickerButton": _("Mirror…"),
        "mirrorSpotifyFollowed": _("Only playlists you made on Spotify can be mirrored: Spotify's terms don't allow copying someone else's playlist to another service."),
        "mirrorPickerNotConfiguredHint": _("Mirroring isn't set up yet — ask an admin to configure a mirror target in Administration."),
        # The identity-row badge's title/aria-label (#507 item 5) — a
        # composed hand+provider icon needs a text equivalent, same
        # "wasn't legible without it" reasoning as #410's error-line fix
        # right below the button that used to carry this.
        "mirroredToHint": _("Mirrored to {provider}"),
        # Coverage of a mirror's last write (mirror_runs): the admin line,
        # its Show list and the playlist row's icon tooltip.
        "mirrorOnTarget": _("{on} / {total} on {sink}"),
        "mirrorNotOnTarget": {"one": _("{n} not on {sink}"), "other": _("{n} not on {sink}")},
        "mirrorRefusedBy": {"one": _("{n} refused by {sink}"), "other": _("{n} refused by {sink}")},
        "mirrorShowMissing": _("Show"),
        "mirrorHideMissing": _("Hide"),
        "mirrorRecentWrites": _("Last writes: {list} on {sink}."),
        "mirrorReasonNotOn": _("Not on {sink}"),
        "mirrorReasonRefused": _("Refused after the write"),
        "mirrorMissingCap": _("Showing {shown} of {n}: each write keeps the first {max}."),
        "mirrorMissingFailed": _("The list could not be loaded."),
        # What a mirror's last write overwrote on its target (mirror_runs):
        # the admin line and its Show list, and the owner's icon tooltip.
        "mirrorOverwritten": {"one": _("{n} edit overwritten"), "other": _("{n} edits overwritten")},
        # The Profile's Navidrome username (#225).
        "subsonicUser": _("Navidrome user {name}"),
        "subsonicNoSuchUser": _("No Navidrome user called {name}"),
        "subsonicClearConfirm": _("Clear {user}'s Navidrome user {name}? Their Navidrome playlists stop being theirs at the next sync."),
        "subsonicPlaylistsOwned": {"one": _("{n} of your Navidrome playlists syncs as yours."),
                                   "other": _("{n} of your Navidrome playlists sync as yours.")},
        "mirrorOverwrittenExplain": _("Changed in {sink} since Trobar last wrote this copy, and undone by this write. Trobar's playlist is the source: edit it there to keep a change."),
        "mirrorOverwrittenExplainFile": _("Changed in the .m3u file since Trobar last wrote it, and undone by this write. Trobar's playlist is the source: edit it there to keep a change."),
        "mirrorChangeDiscarded": _("Added there, removed"),
        "mirrorChangeRestored": _("Removed there, put back"),
        "mirrorShortChip": {
            "one": _("{n} playlist short on a target"),
            "other": _("{n} playlists short on a target"),
        },
        "mirrorAllOnTarget": _("all {n} tracks on {provider}"),
        "mirrorSomeOnTarget": {"one": _("{on} of {n} track on {provider}"),
                               "other": _("{on} of {n} tracks on {provider}")},
        "mirrorTo": _("Mirror to…"),
        "mirroring": _("Mirroring"),
        "mirrorOnHint": _("Kept in sync as a local .m3u file. Click to stop mirroring."),
        "mirrorOffHint": _("Mirror this playlist to a local .m3u file, kept in sync as your library grows."),
        "mirrorFolderUnset": _("No mirror folder configured — set one in Administration > Configuration."),
        "mirrorLastWritten": _("Last written {when}"),
        # Admin > Playlist mirrors: each target by name, what it is (in the
        # nothing-configured explanation), its state, and the two sections'
        # header summaries and warnings.
        "mirrorSinkNames": {
            "filesystem": _(".m3u folder"),
            "subsonic": "Subsonic",
            "jellyfin": "Jellyfin",
            "emby": "Emby",
            "music_assistant": "Music Assistant",
            "plex": "Plex",
        },
        "mirrorSinkWhat": {
            "filesystem": _("for players that read playlist files"),
            "server": _("a playlist on that server"),
        },
        "mirrorStateReady": _("Ready"),
        "mirrorStateConnected": _("Connected"),
        "mirrorStateUnreachable": _("Unreachable"),
        "mirrorStateNotWritable": _("Can't write to the folder"),
        "mirrorStateWriteFailed": {
            "one": _("{n} playlist failed its last write"),
            "other": _("{n} playlists failed their last write"),
        },
        "mirrorStateLidarrIncomplete": _("Needs attention: root folder and profiles not chosen"),
        "mirrorStateRequestFailed": {
            "one": _("{n} playlist's last request failed"),
            "other": _("{n} playlists' last request failed"),
        },
        "mirrorSumTargets": {
            "one": _("{n} mirror target"),
            "other": _("{n} mirror targets"),
        },
        "mirrorSumNoTarget": _("No mirror target"),
        "mirrorNoTargetChip": _("No mirror target set up"),
        "mirrorAlsoAvailable": _("Also available: {names}."),
        "mirrorSumPlaylists": {
            "one": _("{n} playlist"),
            "other": _("{n} playlists"),
        },
        "mirrorFailedChip": {
            "one": _("{n} playlist with a failed write"),
            "other": _("{n} playlists with a failed write"),
        },
        # #428: mirror.py stores a machine-readable mirror_last_error_code
        # alongside mirror_last_error now — a background job has no user
        # locale to translate into, and the same row is read by users with
        # different languages. unset_folder needs no prefix here, since
        # it's fully covered by mirrorFolderUnset above with no detail to
        # append. The other four interpolate an OS exception or a
        # filename, which can never itself be translated (an OSError
        # stringifies in the C library's locale, not the user's) — only
        # the prefix is, the client appends the untranslated detail after it.
        "mirrorErrorNotWritable": _("Mirror folder isn't writable:"),
        "mirrorErrorBadFilename": _("Computed filename is invalid — not writing it:"),
        "mirrorErrorMarkerUnsafe": _("A file already exists that wasn't created by Trobar — not overwriting it:"),
        "mirrorErrorWriteFailed": _("Failed to write mirror file:"),
        # #189: the second sink — a Subsonic/Navidrome server as a write
        # target. Same shape as every filesystem-mirror key above, kept
        # separate rather than parameterized since the two sinks' hint
        # copy genuinely differs (a folder vs. a server) not just in name.
        "subsonicMirrorTo": _("Mirror to Subsonic…"),
        "subsonicMirroring": _("Mirroring to Subsonic"),
        "subsonicMirrorOnHint": _("Kept in sync with your Subsonic/Navidrome mirror-target server. Click to stop mirroring."),
        "subsonicMirrorOffHint": _("Mirror this playlist to your Subsonic/Navidrome mirror-target server, kept in sync as your library grows."),
        "subsonicMirrorUrlUnset": _("No Subsonic mirror target configured — set one in Administration > Configuration."),
        "subsonicMirrorErrorUnreachable": _("Could not reach the Subsonic mirror target:"),
        "subsonicMirrorErrorWriteFailed": _("Failed to write the Subsonic mirror playlist:"),
        # #189 review: none of this playlist's locally-matched tracks were
        # found on the target -- the strong signal of a broken match or a
        # target pointed at the wrong library/account, not an ordinary
        # partial mirror (which stays silent, same as every other sink).
        # #189 review: no detail ever follows this one (see mirror_subsonic.py's
        # no_target_matches branch) -- a trailing colon with nothing after it
        # read as broken. Self-contained, colon-free, same shape as
        # mirrorFolderUnset above for the same reason.
        "subsonicMirrorErrorNoTargetMatches": _("None of this playlist's tracks were found on the Subsonic mirror target."),
        # #189: the third sink — a Jellyfin server as a write target. Same
        # shape as the Subsonic sink's own keys just above; no_target_matches
        # is self-contained/colon-free from the start here, learning from
        # the review that caught the Subsonic one appending a detail that
        # never actually follows it.
        "jellyfinMirrorTo": _("Mirror to Jellyfin…"),
        "jellyfinMirroring": _("Mirroring to Jellyfin"),
        "jellyfinMirrorOnHint": _("Kept in sync with your Jellyfin mirror-target server. Click to stop mirroring."),
        "jellyfinMirrorOffHint": _("Mirror this playlist to your Jellyfin mirror-target server, kept in sync as your library grows."),
        "jellyfinMirrorUrlUnset": _("No Jellyfin mirror target configured — set one in Administration > Configuration."),
        "jellyfinMirrorErrorUnreachable": _("Could not reach the Jellyfin mirror target:"),
        "jellyfinMirrorErrorWriteFailed": _("Failed to write the Jellyfin mirror playlist:"),
        "jellyfinMirrorErrorNoTargetMatches": _("None of this playlist's tracks were found on the Jellyfin mirror target."),
        # #189: the fourth and (per the RFC) final sink — an Emby server as
        # a write target. Same shape as the Jellyfin sink's own keys above.
        "embyMirrorTo": _("Mirror to Emby…"),
        "embyMirroring": _("Mirroring to Emby"),
        "embyMirrorOnHint": _("Kept in sync with your Emby mirror-target server. Click to stop mirroring."),
        "embyMirrorOffHint": _("Mirror this playlist to your Emby mirror-target server, kept in sync as your library grows."),
        "embyMirrorUrlUnset": _("No Emby mirror target configured — set one in Administration > Configuration."),
        "embyMirrorErrorUnreachable": _("Could not reach the Emby mirror target:"),
        "embyMirrorErrorWriteFailed": _("Failed to write the Emby mirror playlist:"),
        "embyMirrorErrorNoTargetMatches": _("None of this playlist's tracks were found on the Emby mirror target."),
        "maMirrorTo": _("Mirror to Music Assistant…"),
        "maMirroring": _("Mirroring to Music Assistant"),
        "maMirrorOnHint": _("Kept in sync with a copy in Music Assistant. Click to stop mirroring."),
        "maMirrorOffHint": _("Mirror this playlist to Music Assistant, kept in sync as your library grows."),
        "maMirrorUrlUnset": _("Music Assistant isn't connected: set it up in Administration > Configuration."),
        "maMirrorErrorUnreachable": _("Could not reach Music Assistant:"),
        "maMirrorErrorWriteFailed": _("Failed to write the Music Assistant copy:"),
        "maMirrorErrorNoTargetMatches": _("None of this playlist's tracks were found in Music Assistant's library."),
        "maMirrorErrorReadback": _("Music Assistant's copy doesn't hold what was written:"),
        "plexMirrorTo": _("Mirror to Plex…"),
        "plexMirroring": _("Mirroring to Plex"),
        "plexMirrorOnHint": _("Kept in sync with your Plex mirror-target server. Click to stop mirroring."),
        "plexMirrorOffHint": _("Mirror this playlist to your Plex mirror-target server, kept in sync as your library grows."),
        "plexMirrorUrlUnset": _("No Plex mirror target configured — set one in Administration > Configuration."),
        "plexMirrorErrorUnreachable": _("Could not reach the Plex mirror target:"),
        "plexMirrorErrorWriteFailed": _("Failed to write the Plex mirror playlist:"),
        "plexMirrorErrorNoTargetMatches": _("None of this playlist's tracks were found on the Plex mirror target."),
        "plexMirrorErrorReadback": _("Plex's copy doesn't hold what was written:"),
        # "Request missing albums" — not a mirror sink (Lidarr isn't a
        # copy destination, it's asked to acquire what's missing), and,
        # unlike the sinks, not shown at all until Lidarr is configured.
        # Shown, an off button is disabled only when there is nothing to
        # ask for, with a hint for each case: no gaps at all, or gaps with
        # no album, neither from their provider nor found in MusicBrainz.
        # The not-configured hint names a run's unset_target error.
        "lidarrRequestTo": _("Request missing albums…"),
        "lidarrRequesting": _("Requesting missing albums"),
        "lidarrRequestOnHint": _("Missing albums are requested from Lidarr as new gaps appear. Click to stop."),
        "lidarrRequestOffHint": _("Request this playlist's missing albums from your configured Lidarr instance, monitor-only — Lidarr's own scheduled search finds them later."),
        "lidarrRequestNotConfiguredHint": _("Lidarr requests aren't set up yet — ask an admin to configure a Lidarr connection in Administration."),
        "lidarrRequestNoAlbumDataHint": _("This playlist's source doesn't provide album information for unresolved tracks, so nothing here can be requested."),
        # A playlist with no gaps at all is not short of album data.
        "lidarrRequestNothingMissingHint": _("Nothing is missing from this playlist, so there is nothing to request."),
        "lidarrRequestLastRun": _("Requested {n} albums, last run {when}"),
        # lidarr_request_last_error_code is one of 'unset_target' (reuses
        # lidarrRequestNotConfiguredHint above, same as mirrorFolderUnset's
        # own reuse), 'partial', or 'failed' — a run touches potentially
        # several albums, so this is deliberately just "at least one album
        # in the last run" granularity (#494's own settled decision:
        # minimal feedback by design, not a per-album error list), with the
        # untranslated reason code from lidarr_requests.py appended after a
        # translated prefix, same shape as the mirror sinks' own error keys.
        "lidarrRequestErrorPartial": _("An album was added to Lidarr but couldn't be put on the wanted list:"),
        "lidarrRequestErrorFailed": _("Failed to request an album from Lidarr:"),
        # The Gaps sub-tab of Playlists: every visible playlist's unresolved
        # tracks, grouped by album, with bulk exclude and Lidarr requests.
        "gapsTab": _("Gaps"),
        "playlistsListTab": _("Playlists"),
        "gapsIntro": _("Tracks in the playlists you can see that don't match anything in your library, grouped by album. Exclude one to stop flagging it: it doesn't change what syncs to a device."),
        "gapsTotal": _("{tracks} tracks in {playlists} playlists"),
        "gapsEmpty": _("Nothing missing: every track in the playlists you can see is in your library, or excluded."),
        "gapsEmptyFiltered": _("No gaps match these filters."),
        "gapsLoadError": _("Couldn't load the gaps."),
        "gapsOwner": _("Owner"),
        "gapsEveryone": _("Everyone"),
        "gapsNoOwner": _("No owner"),
        "gapsSource": _("Source"),
        "gapsAllSources": _("All sources"),
        "gapsShowExcluded": _("Show excluded"),
        "gapsFromMusicBrainz": _("(from MusicBrainz)"),
        "gapsOneTrack": _("1 track"),
        "gapsTracks": _("{n} tracks"),
        "gapsNoAlbum": _("No album known"),
        "gapsNoAlbumHint": _("can be excluded, not requested"),
        "gapsIn": _("In"),
        "gapsShared": _("shared"),
        "gapsExcludedTag": _("excluded"),
        "gapsSelected": _("{albums} albums selected ({tracks} tracks)"),
        "gapsRequest": _("Request from Lidarr"),
        "gapsExclude": _("Exclude"),
        "gapsInclude": _("Include again"),
        "gapsCancel": _("Cancel"),
        "gapsRequested": _("Requested from Lidarr, {when}"),
        "gapsNoSuchArtist": _("Lidarr found no such artist"),
        "lidarrReasonNotSetUp": _("Lidarr isn't set up any more"),
        "lidarrReasonNoAnswer": _("Lidarr didn't answer, or answered with an error"),
        "lidarrReasonRefused": _("Lidarr didn't accept it"),
        "lidarrReasonIncomplete": _("Lidarr's answer was incomplete"),
        "lidarrReasonNotMonitored": _("Lidarr didn't accept the change"),
        "gapsRequestQueued": _("Asked Lidarr for {n} albums. Each one shows here once Lidarr has answered."),
        "gapsRequestNothing": _("Nothing was asked: none of those albums is an open gap any more."),
        "gapsActionError": _("That didn't work. Try again."),
        # #297 step 2: background-jobs admin panel.
        "jobsRunning": _("Running"),
        "jobsQueued": _("Queued"),
        "jobsFailed": _("Failed"),
        "jobsDone": _("Completed"),
        "jobsNone": _("No background jobs yet."),
        "jobsAllClear": _("Nothing running or waiting."),
        "jobsRetry": _("Retry"),
        "jobsCancel": _("Cancel"),
        "jobsCancelling": _("Cancelling…"),
        "jobsCancelled": _("Cancelled"),
        "jobsRetrying": _("Retrying…"),
        "jobsAttempts": _("attempt {n} of {max}"),
        "jobsStarted": _("started {when}"),
        "jobsFinished": _("finished {when}"),
        # #297 step 3: live progress for a running job.
        "jobsProgress": _("{done} of {total} files"),
        # #360: fingerprint_backfill processes tracks, not files — its rows
        # already have a fingerprint by the time this job sees them, it's only
        # doing the AcoustID/MusicBrainz lookup, so "files" would describe
        # work this job doesn't do.
        "jobsProgressTracks": _("{done} of {total} tracks"),
        "jobsProgressAlbums": _("{done} of {total} albums"),
        "jobsPlaylistsSynced": {"one": _("{n} playlist synced"), "other": _("{n} playlists synced")},
        "jobsCounting": _("counting files…"),
        # #357: the Library tab's scan progressbar needs an accessible name
        # (WCAG's "Name From: author" requirement for role=progressbar) —
        # unlike the admin panel, where each job row already has a visible
        # type label to point aria-labelledby at, there's only ever one scan
        # here, so a fixed translated label is simpler than inventing one.
        "libraryScanProgressLabel": _("Library scan progress"),
        "libraryScanRunning": _("Scanning the library."),
        "libraryScanRunningSince": _("Scanning the library since {when}."),
        "libraryScanQueuedSince": _("Scan waiting since {when}: it starts once the background jobs ahead of it have finished."),
        # #332: the delete-user dialog. Counts are pluralised the same way
        # relativeTime's are (an {one,other} pair resolved by Intl.PluralRules),
        # because "1 devices" in a blocking message reads as a bug in itself.
        "deleteUserTitle": _("Delete \u201c{username}\u201d?"),
        "deleteUserBlocked": _("This account can't be deleted yet — it still owns:"),
        "deleteUserBlockedHint": _(
            "Delete those first. Ownership can't be transferred from here: delegation lets "
            "someone else manage a device without owning it, and a playlist's owner only "
            "changes by re-syncing it."),
        "deleteUserConfirm": _("This permanently deletes the account."),
        "deleteUserAlsoRemoved": _(
            "Their Last.fm, ListenBrainz, Tidal and Spotify connections go with it, along "
            "with any delegations and pending device enrolments."),
        "deleteAccount": _("Delete account"),
        "deleting": _("Deleting…"),
        "blockerDevices": {"one": _("{n} device"), "other": _("{n} devices")},
        "blockerSelections": {"one": _("{n} selection"), "other": _("{n} selections")},
        "blockerPlaylists": {"one": _("{n} playlist"), "other": _("{n} playlists")},
        # #333: last_error shown against a job that is NOT failed — it describes a
        # previous attempt, not the current state.
        "jobsPreviousError": _("previous attempt: {error}"),
        "jobsCheckedCount": _("{n} checked"),
        "jobsQueuedAt": _("queued {when}"),
        "jobsError": _("Couldn't load or update — try again."),
        "shared": _("Shared"),
        "private": _("Private"),
        # The review of one's own shared playlists. sharedOnDevices counts the
        # people, the other two the playlists; Several: on several people's devices.
        "sharedLine": {"one": _("{n} of your playlists is shared"), "other": _("{n} of your playlists are shared")},
        "sharedOnDevices": {"one": _("On a device of {names}"), "other": _("On devices of {names}")},
        "sharedReviewWarn": {
            "one": _("{n} of them is on a device of {names}. If you make it private, it is removed from it at its next sync."),
            "other": _("{n} of them are on a device of {names}. If you make them private, they are removed from it at its next sync.")},
        "sharedReviewWarnSeveral": {
            "one": _("{n} of them is on devices of {names}. If you make it private, it is removed from them at their next sync."),
            "other": _("{n} of them are on devices of {names}. If you make them private, they are removed from them at their next sync.")},
        # An admin says whose a playlist is when its source names no member.
        # {source} is a connection's name, {owner} someone's name there; ownerWarn
        # counts the devices, {names} are the members they belong to.
        "noOwner": _("No owner"),
        "noOwnerHint": _("Visible to every account. Click to give it to someone."),
        "setOwner": _("Set the owner…"),
        "ownerTitle": _("Who does “{title}” belong to?"),
        "ownerFromConnection": _("It comes from the household's {source} connection, which doesn't say whose it is."),
        "ownerFromOther": _("It comes from the household's {source} connection. Its owner there, {owner}, isn't linked to an account here."),
        "ownerFromFiles": _("It comes from a playlist file in your music folder, which doesn't say whose it is."),
        "ownerEveryone": _("Everyone"),
        "ownerEveryoneNote": _("Every account sees it."),
        "ownerMemberNote": _("Private to them until they share it. Admins still see it."),
        "ownerWarn": {
            "one": _("{n} device of {names} has it. It is removed from it at its next sync."),
            "other": _("{n} devices of {names} have it. It is removed from them at their next sync.")},
        "playlistSharedHint": _("Visible to everyone in the household. Click to make it private."),
        "playlistPrivateHint": _("Only visible to you (and the admin). Click to share it."),
        "inferredOriginHint": _("Its tracks closely match a {provider} playlist — likely imported into Roon from there."),
        "sharedByOwner": _("shared by {name}"),
        "unknownProvider": _("Unknown source"),
        # A playlist made on one of the user's devices: the device's name.
        "fromDevice": _("From {name}"),
        "syncToDevice": _("Sync {item} to {device}"),
        "roonProfileForUser": _("Roon profile for {name}"),
        "save": _("Save"),
        "loading": _("Loading…"),
        "refresh": _("Refresh"),
        "roonProfileSuggested": _("suggested: {name}"),
        # #262: same per-user mapping idea, generalized to Jellyfin/Emby —
        # a single shared key rather than roonProfileSuggested's own,
        # since the hint text itself doesn't vary by provider.
        "jellyfinUserForUser": _("Jellyfin account for {name}"),
        "embyUserForUser": _("Emby account for {name}"),
        "userMappingSuggested": _("suggested: {name}"),
        "setPassword": _("Set password"),
        "changePassword": _("Change password"),
        "lastSeen": _("Seen {time}"),
        # #229: distinct from lastSeen — see sync_state.sync_status()'s own
        # comment for why last_seen_at alone can't be trusted for this.
        "syncStatusSynced": _("Synced {time}"),
        "syncStatusSyncing": {"one": _("Syncing… {n} track left"), "other": _("Syncing… {n} tracks left")},
        "syncStatusNeverSynced": _("Nothing synced yet"),
        # Status, a member's view (GET /api/status/mine).
        "statusMineSynced": _("synced {time}"),
        "statusMineLastSynced": _("last synced {time}"),
        "statusMineUpToDate": _("up to date"),
        "statusMineWaiting": {"one": _("{n} track waiting for the next sync"),
                              "other": _("{n} tracks waiting for the next sync")},
        "statusMineNoDevices": _("No device of yours yet."),
        "statusMineNoAccounts": _("No service is linked to your profile."),
        "statusMineConnected": _("connected"),
        "statusMineReconnect": _("connected, read only: reconnect to share playlists"),
        "statusMineUnreachable": _("doesn't answer"),
        "statusMineLastfmRefusedOwn": _("refused: this key needs Last.fm Pro"),
        "statusMineLastfmRefusedServer": _("refused: this server's key needs Last.fm Pro"),
        "statusMineKoitoGated": _("asks for a sign-in: add your API key"),
        "statusMineKoitoRefused": _("refused your API key"),
        "statusMineOpenProfile": _("Open in Profile"),
        # #309: announced once when the wizard hands the user over, since
        # the first scan now runs in the background instead of blocking.
        "firstScanStarted": _("Scanning your library now — browse away, it fills in as it goes."),
        "firstScanNotStarted": _("Setup saved, but the library scan didn't start. Use Rescan on the Library tab."),
        "syncCompleteToast": _("{name} finished syncing"),
        # #416: fan-out used to say nothing beyond the basket icon vanishing
        # — indistinguishable from "Clear". count/skipped come straight from
        # POST /api/basket/fan-out's own response.
        "basketTracksToGo": {"one": _("{n} track to go"), "other": _("{n} tracks to go")},
        "basketOnDevice": _("on the device"),
        "playlistPageSelectedBy": _("selected by {name}"),
        "playlistPageOwner": _("owned by {name}"),
        "playlistPageReadOnly": _("read-only here: its content follows {source}"),
        "playlistPageNoArtist": _("unknown artist"),
        "playlistPageNowhere": _("Not on any device yet."),
        "playlistPageMadeOn": _("It's already on {name}, where it was made. No other device gets it yet."),
        "playlistPageTracks": {"one": _("{n} track"), "other": _("{n} tracks")},
        "playlistOpenPage": _("Open {title}"),
        "basketFanOutToast": {
            "one": _("{n} item queued to {devices}"),
            "other": _("{n} items queued to {devices}"),
        },
        # #416 part 2: a basket item whose type predates #352's validation
        # (or a hand-edited DB) is skipped during fan-out and still cleared
        # with the rest -- the backend already reported this in `skipped`,
        # the frontend just used to throw it away.
        "basketFanOutSkipped": _("{n} skipped (unrecognized type)"),
        # #416 part 3: the single-item buttons need a dynamic label (JS
        # t(), not the static Jinja {{ _() }} the rest of the template
        # uses) since which one shows depends on reactive
        # $store.basket.has() state, not the page's initial render.
        #
        # #501: "Select" and "Add to basket" collapse into one button
        # everywhere — clicking it always opens the device picker now.
        # inBasket ("In basket") is still exactly the right word for the
        # staged state (it's still literally the basket). syncTo below is
        # the not-yet-staged label on a row; addToBasket is the album dialog's.
        "inBasket": _("In basket"),
        "addToBasket": _("Add to basket"),
        "syncTo": _("Sync to…"),
        # The Library artist-header button keeps its own more specific
        # not-yet-staged label (this syncs the WHOLE artist, not one
        # album) instead of the generic syncTo above; inBasket covers its
        # staged state the same way.
        "syncEntireArtist": _("Sync entire artist"),
        # #501: the device picker's two actions, replacing the old single
        # Confirm. addAndSendNowWithCount's {n} is what THIS click would
        # actually send — items already staged for the checked device(s)
        # plus the new one(s) — shown only once that count is more than
        # just the new item(s), so a quick single add into an empty
        # section still reads as the plain, unqualified action. This is
        # the fix for the edge case the issue itself calls out: a device's
        # section already holding several staged items must not silently
        # ride along on a quick unrelated add without being visible first.
        "addAndKeepBrowsing": _("Add & keep browsing"),
        "addAndSendNow": _("Add & send now"),
        "addAndSendNowWithCount": {
            "one": _("Add & send now ({n} item)"),
            "other": _("Add & send now ({n} items)"),
        },
        "creating": _("Creating…"),
        # #233: repurposed from the old standalone "+ New device" button —
        # same action (createDevice()), now the submit button inside the
        # guided Add Device modal's direct-token branch, so the "+" no
        # longer fits.
        "newDevice": _("Create device"),
        "addDevice": _("+ Add device"),
        "generatePairingCode": _("Generate pairing code"),
        "enrollHintMobile": _("Scan the QR code shown next in the Trobar app, or type the code in by hand."),
        "enrollHintWatch": _("Garmin can't scan a QR code — open Garmin Connect Mobile's settings for this app and enter the code shown next."),
        "newLocalAccount": _("+ Local account"),
        "newDelegation": _("+ Delegate"),
        "usageNoLimit": _("{used} GB used"),
        "usageWithLimit": _("{used} / {max} GB"),
        "usageWaiting": _("{size} still to send"),
        "overLimitSuffix": _(" — over limit"),
        "realFreeSpace": _("Actual free space on device: {free} GB"),
        "limitExceedsCapacitySuffix": _(" — the configured limit exceeds physical capacity!"),
        "usedOfTotal": _("{used} / {total} GB"),
        "pickerSendSize": _("{gb} GB"),
        "pickerLegendUsed": _("Used"),
        "pickerLegendThisSend": _("This send"),
        "pickerLegendRoomLeft": _("Room left"),
        "pickerLegendDoesntFit": _("Doesn't fit"),
        "pickerUsedOfCap": _("{used} GB used of {cap} GB ({why})"),
        "pickerCapLimit": _("its limit"),
        "pickerCapFree": _("the device's free space"),
        "pickerCapFreeReserve": _("the device's free space, keeping {reserve} GB free"),
        "pickerThisSend": _("this send {gb} GB"),
        "pickerThisSendLeft": _("this send {gb} GB · {left} GB left"),
        "pickerThisSendNeeds": _("this send needs {gb} GB"),
        "pickerOverLimit": _("Over by {gb} GB (its limit). You can still send it; the limit is what the Devices tab warns about, and nothing refuses it."),
        "pickerDoesntFitFree": _("Doesn't fit: needs {gb} GB more than the device's free space. Free some space on the device or send less."),
        "pickerDoesntFitFreeReserve": _("Doesn't fit: needs {gb} GB more than the device can take while keeping {reserve} GB free. Free some space on the device or send less."),
        "never": _("never"),
        "justNow": _("just now"),
        "minutesAgo": {"one": _("{n} minute ago"), "other": _("{n} minutes ago")},
        "hoursAgo": {"one": _("{n} hour ago"), "other": _("{n} hours ago")},
        "yesterday": _("yesterday"),
        "daysAgo": {"one": _("{n} day ago"), "other": _("{n} days ago")},
        "weeksAgo": {"one": _("{n} week ago"), "other": _("{n} weeks ago")},
        "monthsAgo": {"one": _("{n} month ago"), "other": _("{n} months ago")},
        "yearsAgo": {"one": _("{n} year ago"), "other": _("{n} years ago")},
        "historyDownSome": {"one": _("{sources} didn't answer, so its most-played albums are missing below."),
                            "other": _("{sources} didn't answer, so their most-played albums are missing below.")},
        "historyDownAll": _("{sources} didn't answer"),
        "ruleLastfmRefused": _("Last.fm refused the API key"),
        "mostPlayedDown": _("{sources} didn't answer, so the chart can't be drawn right now."),
        "period_7day": _("Last 7 days"),
        "period_1month": _("Last month"),
        "period_3month": _("Last 3 months"),
        "period_6month": _("Last 6 months"),
        "period_12month": _("Last year"),
        "period_overall": _("All time"),
        "scanResultText": _("Last scan: {added} added, {updated} updated, {removed} removed ({unchanged} unchanged)."),
        "scanSkippedDirs": {"one": _("{n} folder couldn't be read; its tracks were kept."),
                            "other": _("{n} folders couldn't be read; their tracks were kept.")},
        "scanMoved": {"one": _("{n} file moved and kept its track."),
                      "other": _("{n} files moved and kept their tracks.")},
        "scanUnreadableFiles": {"one": _("{n} file couldn't be read; its track was kept."),
                                "other": _("{n} files couldn't be read; their tracks were kept.")},
        "scanVanishedFiles": {"one": _("{n} file disappeared during the scan."),
                              "other": _("{n} files disappeared during the scan.")},
        "scanFromFolder": {"one": _("{n} file had no usable tags and was named from its folder."),
                           "other": _("{n} files had no usable tags and were named from their folders.")},
        "confirmDeleteAdminUser": _('Permanently delete the account "{username}"? Fails if this account still owns devices, selections, or playlists — delete or reassign those first.'),
        "resetPassword": _("Reset password"),
        "resetPasswordFor": _('Reset password for "{username}"'),
        "genericFailure": _("Failed ({error})"),
        "confirmRevokeDelegation": _("{grantee} will no longer be able to manage {target}'s devices. Continue?"),
        "confirmUnpinDevice": _('Remove "{name}" from your list? You will no longer manage it until you add it again.'),
        "confirmClearBasket": {"one": _("Clear the basket? Its {n} item is removed; nothing on your devices changes."),
                               "other": _("Clear the basket? Its {n} items are removed; nothing on your devices changes.")},
        "confirmRemoveAvatar": _("Remove your profile picture?"),
        "confirmAutofitOff": _('Turn off auto-fill for "{name}"? The albums it picked are removed from the device at its next sync, unless another selection includes them.'),
        "confirmAutofitOffKept": _('Turn off auto-fill for "{name}"? Its albums stay on the device while Keep device content is on, and turning auto-fill back on picks them afresh.'),
        "confirmKeepContentOff": _('Let the server manage "{name}" again? Tracks on it that no selection includes are removed at its next sync.'),
        "confirmKeepContentOffCount": {
            "one": _('Let the server manage "{name}" again? This will remove {n} track from it at its next sync: no selection includes it.'),
            "other": _('Let the server manage "{name}" again? This will remove {n} tracks from it at its next sync: no selection includes them.')},
        "confirmCancelJob": _("Cancel this {type} job?"),
        "confirmStopJob": _("Stop this running {type} job? It stops at its next safe point."),
        "confirmRegenerateToken": _('Get a config file for "{name}", for a desktop app too old to read pairing codes? A new token is issued: the current one stops working immediately, and whatever is paired with it must be paired again.'),
        "addMobileDevice": _("Add a mobile device"),
        "enrollHelp": _("In the Trobar app, scan this QR or enter the code below. It works once and expires after 20 minutes."),
        "repairDeviceTitle": _('Re-pair "{name}"'),
        "repairDeviceHelp": _("In the Trobar app, scan this QR or enter the code below. The app reconnects to this device and keeps its music, settings and history. It works once and expires after 20 minutes."),
        "pairDeviceTitle": _('Pair "{name}"'),
        # The desktop app: no QR scanner, so the dialog also shows the URL.
        "pairDesktopHelp": _("In the Trobar desktop app, open the card or folder and enter this server's URL and the code below. The device keeps its name, music and settings. The code works once and expires after 20 minutes."),
        "confirmRepairDevice": _('Re-pair "{name}" with a fresh app install? The app keeps this device\'s music, settings and history. Whatever is paired now keeps working until the new app uses the code, within the 20 minutes before it expires; from then on, only the new app can sync.'),
        "repairFailed": _("Could not create a re-pairing code ({error})"),
        "confirmDeleteDevice": _('Permanently delete "{name}"? Its assigned selections will be unassigned (not deleted) and its token will stop working immediately.'),
        "confirmTranscodeChange": _('Change the format for "{name}"? Every synced track gets a new file name, so the next sync re-downloads everything and removes the old files.'),
        "transferTitle": _("This device replaces…"),
        "transferHelp": _("Pick the old device this one is taking over from. Its selections and settings move over, and the old device is deleted. By default its synced tracks are re-downloaded fresh — check below if this device already has them."),
        "transferButton": _("Transfer"),
        "transferAssumePresentLabel": _("This device already has these files (e.g. a cloned card)"),
        "transferTypeMismatchWarning": _("Different device type — the inherited storage limit and auto-fit settings may not make sense here."),
        "confirmTransferDevice": _('"{new}" will take over everything "{old}" currently syncs (tracks, selections, and settings), and "{old}" will be permanently deleted. Continue?'),
        "apiTokenMeta": _("Created {created} — last used {used}"),
        "confirmRevokeApiToken": _('Revoke "{name}"? Anything using this token will stop working immediately.'),
        "saveFailedCheckHostPort": _("Save failed ({error}) — check the host/port."),
        "saveFailedRetry": _("Save failed ({error}) — try again."),
        "scanRefreshFailed": _("Refresh after scan failed ({error}) — reload the page."),
        "createFailedRetry": _("Creation failed ({error}) — try again."),
        "addedTime": _("Added {time}"),
        "listenedRecently": _("Recently played"),
        "playCount": {"one": _("{n} play"), "other": _("{n} plays")},
        "playlistFallback": _("Playlist #{id}"),
        "autofitSummary": _("{albums} albums · {gb} GB of most-played"),
        "autofitNoLastfm": _("Set up a listening history account on the owner's Profile to rank most played"),
        "autofitBudgetFull": _("Manual selections already fill the storage limit"),
        "autofitEmpty": _("No matching albums found in the library yet"),
        "autofitFillPreview": _("≈ {gb} GB · ≈ {tracks} tracks (estimate)"),
        "autofitFillPercentLabel": _("Fill percentage for {name}"),
        "healthUnmatched": _("Playlist tracks with no local match"),
        "healthUnknown": _("Tracks tagged Unknown Artist/Album"),
        "healthDuplicates": _("Possible duplicate tracks"),
        # #364: population A (fingerprint pass gave up) is a normal problem
        # category — genuinely actionable, so it reads the same as the three
        # above. Population B is deliberately NOT here: it's rendered as its
        # own informational block below, not a chart/pill category, so it
        # can't be mistaken for a problem when it's often just an unindexed
        # recording.
        "healthFingerprintFailed": _("Files that couldn't be read or fingerprinted"),
        # #847: each file with fpcalc's reason in words (its own words follow
        # them, untranslated), when it was first seen and last tried, and
        # when it is tried next.
        "healthFpHint": _("A file leaves this list as soon as it reads again."),
        "healthFpStillFails": _("Still fails"),
        "healthFpFailedOnce": _("Failed once"),
        "healthFpFingerprinted": _("Fingerprinted"),
        "healthFpSeen": _("First seen {first} · last try {last}"),
        "healthFpSeenOnce": _("First seen {first}"),
        "healthFpNextChange": _("Next try: when the file changes, or at a full rescan"),
        "healthFpNextScan": _("Next try: at the next scan"),
        "healthFpReason_no_audio": _("No audio could be decoded from it"),
        "healthFpReason_too_short": _("Too short to fingerprint"),
        "healthFpReason_not_audio": _("No audio stream in the file"),
        "healthFpReason_cant_open": _("Couldn't open the file"),
        "healthFpReason_damaged": _("Damaged: the audio can't be decoded"),
        "healthFpReason_other": _("Couldn't fingerprint it"),
        # A file the library scan found but couldn't read; the system's own
        # reason follows, untranslated.
        "healthScanUnreadable": _("Couldn't read the file"),
        # A folder the library scan couldn't open, so the files inside were
        # never seen; the system's own reason follows, untranslated.
        "healthScanUnreadableFolder": _("Couldn't read the folder"),
        # Shown in place of a folder name when the folder that couldn't be
        # opened is the music folder itself.
        "healthScanMusicFolder": _("The music folder"),
        "healthFpDamaged": _("Damaged partway: fingerprinted from the part that reads"),
        "healthUnidentified": _("Not found in AcoustID/MusicBrainz"),
        "healthUnidentifiedHint": _(
            "Fingerprinted successfully, but no match in either database — often just "
            "means the recording isn't indexed there (live recordings, bootlegs, "
            "self-released or local music, much classical). Not necessarily a problem."),
        # #365: DATA_DIR-on-a-network-filesystem alert. Composed from the raw
        # filesystem type (not the console warning text, which is untranslated
        # and styled for stdout) so it goes through the same catalog as
        # everything else in this panel.
        "healthNetworkDataDir": _(
            "DATA_DIR is on a network filesystem ({type}). SQLite needs working file "
            "locking, which network shares don't reliably provide — this can corrupt "
            "your database and lose your selections, device pairings and playlists. "
            "Move DATA_DIR to local disk; a network-mounted music library is fine, "
            "Trobar only reads it."),
        "healthLastScanned": _("Library last scanned {time}"),
        # #389: distinct-raw-peer-count alert, same "compose the translated
        # message from a raw value" pattern as healthNetworkDataDir above.
        "healthExposureWarning": _(
            "This instance has been reached directly by {count} different addresses "
            "in the last week while TROBAR_TRUSTED_PROXY is left at its default "
            "(\"*\"). If this container's port is only reachable through your "
            "reverse proxy, this just means the proxy's own address changed — "
            "otherwise, the per-IP brute-force rate limiter may not be protecting "
            "what you think it is, since anyone who can reach this port can claim "
            "to be any address. See Networking & Reverse Proxy in the docs."),
        # #389 (review feedback): the always-shown neutral counterpart —
        # otherwise a signal that only ever speaks up past its threshold
        # is indistinguishable from one that's silently never seeing
        # anything, on a deployment where it can't work at all.
        "healthExposureCount": {
            "one": _("{n} distinct address has reached this instance directly in the last week"),
            "other": _("{n} distinct addresses have reached this instance directly in the last week"),
        },
        # #362: "make the next scheduled run visible" was explicit in the
        # issue — an enabled schedule nobody can see is the same invisible-
        # background-mechanism problem #297 set out to fix.
        "nextScheduledScan": _("Next scheduled scan: {when}"),
        "nextScheduledPlaylistSync": _("Next scheduled playlist sync: {when}"),
        "showLicense": _("Show license"),
        "hideLicense": _("Hide license"),
        "showNotices": _("Show third-party notices"),
        "hideNotices": _("Hide third-party notices"),
        "updateChecking": _("Checking…"),
        "updateAvailable": _("Update available: {tag} — see the releases page."),
        "libraryNoMatch": _("No artist or album matches “{q}”"),
        "updateUpToDate": _("You are running the latest release ({tag})."),
        "updateCheckFailed": _("Could not reach GitHub ({error}) — try again later."),
        "aboutLoadFailed": _("Could not load the text ({error})."),
        # #508: the "duel the bard" Easter egg — kept to two strings (win/
        # lose) with a shared {winner, winner_count, loser, loser_count}
        # param shape rather than separately templating what was picked,
        # per the issue's own "keep the string count deliberately small".
        "quizCorrect": _("Correct — {winner} has {winner_count} albums, {loser} has {loser_count} albums."),
        "quizIncorrect": _("Not quite — {winner} actually has {winner_count} albums, {loser} has {loser_count} albums."),
    }
