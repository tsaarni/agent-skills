sslkeylog.c by Peter Wu, GPLv3+. Unmodified copy of
https://github.com/Lekensteyn/wireshark-notes/blob/master/src/sslkeylog.c
(also https://git.lekensteyn.nl/peter/wireshark-notes, last change 2019-11-20 "add macOS support").

LD_PRELOAD library that writes OpenSSL TLS secrets to $SSLKEYLOGFILE (NSS key log format).
On OpenSSL >= 1.1.1 (incl. 3.x) it hooks SSL_new() and installs SSL_CTX_set_keylog_callback().
Needed only when OpenSSL is built without enable-sslkeylog (Ubuntu 26.04, Debian 13, Alpine).

Build: cc sslkeylog.c -shared -o libsslkeylog.so -fPIC -ldl
Use:   LD_PRELOAD=./libsslkeylog.so SSLKEYLOGFILE=keys.log <program>
