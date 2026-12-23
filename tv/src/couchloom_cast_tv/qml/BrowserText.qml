pragma Singleton
import QtQuick

// The words of Browser access (T23-T26): the receiver sends step ids and reason codes
// (CONTRACT section 13); this is what people read, with what to change.
QtObject {
    function step(id: string): string {
        switch (id) {
        case "name": return i18n("Name")
        case "connection": return i18n("Connection")
        case "certificate": return i18n("Certificate")
        case "receiver": return i18n("Reaches this TV")
        case "headers": return i18n("Headers")
        case "cookies": return i18n("Sign-in cookie")
        case "websocket": return i18n("Live updates")
        case "page": return i18n("Web app")
        }
        return id
    }

    // Why a step failed (or warns), and what to do about it.
    function reason(code: string, detail: string): string {
        switch (code) {
        case "dns": return i18n("The name is not known on this network. Add a DNS record for it that points to the proxy.")
        case "dns_unusable": return i18n("The name points to %1, which phones cannot use. Point it to the proxy.", detail)
        case "unreachable": return i18n("Nothing answers at %1. Check that the proxy runs and its firewall allows it.", detail)
        case "tls": return i18n("The address answers, but not with HTTPS.")
        case "cert_untrusted": return i18n("The certificate is not from an authority phones trust. Use one from Let’s Encrypt or similar.")
        case "cert_expired": return i18n("The certificate has expired. Check why the proxy did not renew it.")
        case "cert_name": return i18n("The certificate is for another name.")
        case "cert_expiring": return i18n("Works, but ends in %1 days and should have been renewed by now.", detail)
        case "no_answer": return i18n("No answer in time.")
        case "proxy_unreachable": return i18n("The proxy answers but cannot reach this TV at %1.", detail)
        case "proxy_address": return i18n("The proxy connects from %1. Enter that address as the proxy’s computer.", detail)
        case "proxy_secret": return i18n("The proxy did not send this TV’s secret. Copy the proxy configuration again.")
        case "redirect": return i18n("The address sends browsers to another page.")
        case "blocked": return i18n("The proxy refuses, or asks for its own sign-in. Turn that off for this name.")
        case "other_site": return i18n("Another site, or another TV, answers at this address.")
        case "host_header": return i18n("The proxy must pass on the Host header.")
        case "origin_header": return i18n("The proxy must pass on the Origin header unchanged.")
        case "forwarded_for": return i18n("Works, but without X-Forwarded-For every phone looks like the proxy.")
        case "cookie_dropped": return i18n("The proxy must pass cookies both ways.")
        case "cookie_changed": return i18n("The proxy changes the cookie. It must stay Secure and as this TV sent it.")
        case "websocket_blocked": return i18n("The proxy must allow WebSocket connections.")
        case "page_missing": return i18n("The web app does not open at this address. Forward every path.")
        case "page_headers": return i18n("The proxy removes the page’s security headers.")
        case "listener": return i18n("This TV could not open its port for the proxy. Another program may use it.")
        }
        return i18n("Something went wrong. Test again.")
    }

    // The first problem of a `browser` block, with its detail from the last test.
    function problem(browser: var): string {
        const steps = (browser.last || {}).steps || []
        const step = steps.find(s => s.reason === browser.reason) || {}
        return reason(browser.reason || "", step.detail || "")
    }

    function testedAt(last: var): string {
        return cast.daysAgo(last.at) === 0 ? cast.timeOf(last.at) : cast.dateText(last.at)
    }
}
