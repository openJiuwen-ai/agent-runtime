# Enterprise Authentication Service Integration

Browser PKCE connections in `IDENTITY_FEDERATION_CONFIG_FILE` enable silent renewal by default. Register the full `/auth/federation/<connection_id>/silent-callback` URL with your identity provider. Set `"automatic_silent_renew": false` on a connection to disable renewal. If the user's enterprise access token expires before renewal succeeds, User Web returns to the login page and displays an expiry notice until the user clicks the page. A temporary renewal failure leaves the current token usable until its expiry.
