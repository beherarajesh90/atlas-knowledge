# 0016: Adding documents from a web address

Status: accepted (version 0.2.0)

## Context

Letting people paste a URL means the server makes requests for them. Without care that is a way to reach anything the server can reach: the cloud metadata address, the database, other services on the private network.

## Decisions

Only people who may add documents can do it, and the checks run again when the document is written, because the fetch takes time and a role can change meanwhile. Only `http` and `https` on ports 80 and 443 are allowed, with no credentials in the address and at most 2,048 characters. An optional allow-list limits fetching to named sites and their subdomains. A switch turns the feature off.

The server resolves the name itself and refuses the request if any answer is not a globally routable address, after unwrapping IPv4-mapped, 6to4, Teredo and NAT64 forms. The check runs inside the connection layer, so the address that was checked is the address that is connected to. A second DNS answer cannot send the request somewhere else, because there is no second lookup. Redirects are followed by hand, up to three, and every hop goes through the same checks. Proxy environment variables are ignored, compression is refused so the size cap applies to what is read, the whole fetch has a 10-second deadline, the body is cut off at 20 MB while streaming, and no cookies or caller headers are sent.

No database connection is held while the page loads. The request checks the role in one short transaction, fetches with no connection, then opens a new transaction to check again and write. Each person can have three fetches running at once.

A document remembers the address that was entered, normalised, and the fetch time. It does not store where redirects ended, so a link that always points at the latest page keeps doing so, and a signed link produced by a redirect, which expires, is never saved. "Refresh" fetches the stored address again. An unchanged page creates no new version and says so. A page that went back to an older text reports that older version and adds nothing, because versions are unique by content; the older version stays replaced.

The audit log records the host and path of the address and leaves out the query string, which can hold a token. People who can read a document but not manage it also see the address without its query string.

## Not covered

Pages that need a sign-in or run JavaScript to show their text are not read. Some sites refuse clients they do not know (Wikipedia answers 403 to the fetcher's plain User-Agent); the fetcher does not pretend to be a browser. There is no crawling and no scheduled refresh. The allow-list is per server and not per workspace. A private test setting exists so local tests can fetch from this machine; it is off by default and named so it cannot be switched on by accident.
