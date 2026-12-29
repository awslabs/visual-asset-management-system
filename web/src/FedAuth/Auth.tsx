/*
 * Copyright 2022 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { PropsWithChildren, Suspense, useEffect, useRef, useState } from "react";
import { Amplify } from "aws-amplify";
import { getCurrentUser, signOut, signInWithRedirect } from "aws-amplify/auth";
import { Hub } from "aws-amplify/utils";
import { appCache } from "../services/appCache";
import { OAuth2Client, OAuth2Token, generateCodeVerifier } from "@badgateway/oauth2-client";
import {
    getSecureConfig,
    getAmplifyConfig,
    fetchLoginProfile,
    fetchAllowedApiRoutes,
} from "../services/APIService";
import { default as vamsConfig } from "../config";
import { Authenticator } from "@aws-amplify/ui-react";
import {
    setOAuth2ClientInstance,
    getExternalOAuth2Token,
    externalTokenValidation,
    setExternalOauth2Token,
    externalOAuthTokenProvider,
    syncExternalOAuthUser,
    MISSING_USER_ID_CLAIM_KEY,
    MissingUserIdClaimError,
} from "../utils/authTokenUtils";
import {
    ensureValidSession,
    scheduleExpiryTimer,
    clearExpiryTimer,
    registerFocusRevalidation,
    clearLocalStore,
    clearStoredSession,
    revokeSession,
    SESSION_EXPIRED_KEY,
    SESSION_RETURN_TO_KEY,
} from "../utils/sessionManager";
import {
    OAUTH_CODE_VERIFIER_KEY,
    OAUTH_RETURN_TO_KEY,
    OAUTH_STATE_KEY,
    clearOAuthSignInState,
    generateOAuthState,
    getReturnedOAuthState,
    getSameOriginReturnUrl,
    isOAuthCallback,
    oauthNavigation,
} from "./oauthSignInState";
import { cacheAllowedApiRoutes } from "./allowedApiRoutesCache";

import Button from "@cloudscape-design/components/button";
import Box from "@cloudscape-design/components/box";
import SpaceBetween from "@cloudscape-design/components/space-between";
import loginBgImageSrc from "../resources/img/login_bg.webp";
import logoDarkImageSrc from "../../logo_dark.png";

import LoadingScreen from "../components/loading/LoadingScreen";
import { ErrorBoundary } from "../components/common/ErrorBoundary";
import { APP_LOAD_SLOW_NOTICE_MS } from "../utils/chunkLoadRecovery";
import { Alert } from "@cloudscape-design/components";
import styles from "./loginbox.module.css";
import "@aws-amplify/ui-react/styles.css";
import { Heading, useTheme } from "@aws-amplify/ui-react";

import {
    ALLOWED_API_ROUTES_CACHE_TTL_MILLIS,
    ALLOWED_API_ROUTES_CACHE_KEY,
} from "../common/constants/authRoutes";
import { normalizeFeaturesEnabled } from "../common/constants/featuresEnabled";
import {
    normalizeAssetCapabilities,
    SecureConfigAssetCapability,
} from "../common/assetCapabilities";
import { RuntimeConfigContext } from "../context/RuntimeConfigContext";
import { GlobalHeader } from "./../common/GlobalHeader";
import { Header } from "./../authenticator/Header";
import { Footer, PageFooter } from "./../authenticator/Footer";
import { SignInHeader } from "./../authenticator/SignInHeader";
import { SignInFooter } from "./../authenticator/SignInFooter";
import { useThemeSettings } from "../hooks/useThemeSettings";
import { TopNavigation } from "@cloudscape-design/components";
import logoWhite from "../../logo_white.png";
import { ensureApiStage } from "../utils/apiEndpoint";
import { idpButtonLabel } from "./idpLabel";

/**
 * Additional configuration needed to use federated identities
 */
export interface AmplifyConfigFederatedIdentityProps {
    /**
     * The name of the federated identity provider.
     */
    customFederatedIdentityProviderName: string;
    /**
     * Display name for the identity provider (shown on login button)
     */
    idpDisplayName?: string;
    /**
     * The cognito auth domain
     */
    customCognitoAuthDomain: string;
    /**
     * redirect signin url
     */
    redirectSignIn: string;
    /**
     * redirect signout url
     */
    redirectSignOut: string;
}

interface Config {
    /**
     * The ApiGatewayV2 HttpApi to attach the lambda
     */
    api: string;
    /**
     * region
     */
    region: string;
    /**
     * The Cognito UserPoolId to authenticate users in the front-end
     */
    cognitoUserPoolId: string;
    /**
     * The Cognito AppClientId to authenticate users in the front-end
     */
    cognitoAppClientId: string;
    /**
     * The Cognito IdentityPoolId to authenticate users in the front-end
     */
    cognitoIdentityPoolId: string;

    /**
     * Partition-aware Cognito endpoints supplied by /api/amplify-config.
     * Amplify JS only resolves the `aws` and `aws-cn` partitions, so in the EU
     * Sovereign Cloud it would build `cognito-idp.<region>.amazonaws.com` instead
     * of `.amazonaws.eu`. Optional so older backends without these fields still work.
     */
    cognitoUserPoolEndpoint?: string;

    /**
     * Additional configuration needed for cognito federated auth
     */
    cognitoFederatedConfig?: AmplifyConfigFederatedIdentityProps;

    /**
     * External OAUTH IDP URL Configuration
     */
    externalOAuthIdpURL?: string;

    /**
     * External OAUTH IDP ClientID Configuration
     */
    externalOAuthIdpClientId?: string;

    // /**
    //  * External OAUTH IDP ClientSecret Configuration
    //  */
    // externalOAuthIdpClientSecret?: string;

    /**
     * External OAUTH IDP Scope Configuration
     */
    externalOAuthIdpScope?: string;

    /**
     * External OAUTH IDP Token Endpoint Configuration
     */
    externalOAuthIdpTokenEndpoint?: string;

    /**
     * External OAUTH IDP Authorization Endpoint Configuration
     */
    externalOAuthIdpAuthorizationEndpoint?: string;

    /**
     * External OAUTH IDP Discovery Endpoint Configuration
     */
    externalOAuthIdpDiscoveryEndpoint?: string;

    /**
     * External OAUTH IDP access-token claim whose value is the VAMS user id
     * (`"undefined"` or absent when not set: cognito:username, then username, then sub, as the
     * API authorizer does). Read by authTokenUtils getExternalUserIdClaim.
     */
    externalOAuthIdpUserIdClaim?: string;

    /**
     * VAMS Features that are enabled (normalized to an array when secure-config is applied)
     */
    featuresEnabled?: string[];

    /**
     * VAMS Backend Stackname
     */
    stackName: string;

    /**
     * Amazon Location Service API URL for maps (includes embedded API key)
     */
    locationServiceApiUrl?: string;

    /**
     * Sent by /api/amplify-config and always empty. The web app does not apply it: the Content
     * Security Policy is set by the CloudFront response headers or the ALB listener.
     */
    contentSecurityPolicy?: string;

    /**
     * HTML banner message to be displayed at the top of all web UI pages
     */
    bannerHtmlMessage?: string;

    /**
     * External OAUTH IDP scope added when the user signs in with MFA
     */
    externalOAuthIdpScopeMfa?: string;

    /**
     * Label for the external OAUTH IDP login button
     */
    externalOAuthIdpDisplayName?: string;

    /**
     * Deployed web URL, from secure-config
     */
    webDeployedUrl?: string;
    /**
     * The asset capability registry from /secure-config (empty when none is registered)
     */
    assetCapabilities?: SecureConfigAssetCapability[];

    /**
     * The Regions a bucket registered at run time may be in (deployment Region first), from
     * secure-config; empty with run-time bucket registration off
     */
    runtimeBucketRegions?: string[];

    /**
     * Set on the stand-in object stored when amplify-config could not be loaded
     */
    _configError?: boolean;

    /**
     * Message shown on the configuration error page
     */
    _errorMessage?: string;
}

function configureAmplify(config: Config, setAmpInit: (x: boolean) => void) {
    let api_path = vamsConfig.DEV_API_ENDPOINT === "" ? config.api : vamsConfig.DEV_API_ENDPOINT;
    // Normalize to end with the fixed API Gateway stage ("/api/"). amplify-config already
    // includes the stage (no-op here); a hand-entered dev/base URL (e.g. a bare execute-api
    // host without the stage) gets it appended so downstream API calls resolve correctly.
    if (api_path != undefined && api_path.length > 0) {
        api_path = ensureApiStage(api_path);
    }
    localStorage.setItem("api_path", api_path);

    console.log("DISABLE COGNITO ENV", window.DISABLE_COGNITO);
    console.log("COGNITO_FEDERATED ENV", window.COGNITO_FEDERATED);

    if (window.DISABLE_COGNITO) {
        // External OAuth mode: configure Amplify with custom TokenProvider
        Amplify.configure(
            {},
            {
                Auth: {
                    tokenProvider: externalOAuthTokenProvider,
                },
            }
        );
    } else {
        // Cognito mode: standard Amplify v6 configuration
        // identityPoolId intentionally omitted — VAMS uses Bearer token auth only
        // Amplify's oauth.domain expects a bare hostname (it prepends https:// itself),
        // so strip any scheme the config may carry
        const cognitoAuthDomain = (
            config.cognitoFederatedConfig?.customCognitoAuthDomain || ""
        ).replace(/^https?:\/\//, "");
        Amplify.configure({
            Auth: {
                Cognito: {
                    userPoolId: config.cognitoUserPoolId,
                    userPoolClientId: config.cognitoAppClientId,
                    // Amplify JS resolves endpoints only for the `aws` and `aws-cn`
                    // partitions, so in the EU Sovereign Cloud it builds
                    // `cognito-idp.<region>.amazonaws.com` and sign-in fails (blocked by
                    // the CSP, which correctly allows only `.amazonaws.eu`). The backend
                    // supplies a partition-correct endpoint; honour it when present.
                    ...(config.cognitoUserPoolEndpoint &&
                        config.cognitoUserPoolEndpoint !== "undefined" && {
                            userPoolEndpoint: config.cognitoUserPoolEndpoint,
                        }),
                    loginWith: {
                        oauth: {
                            domain: cognitoAuthDomain,
                            scopes: ["openid", "email", "profile"],
                            redirectSignIn: [window.location.origin],
                            redirectSignOut: [window.location.origin],
                            responseType: "code",
                        },
                    },
                },
            },
        });
    }

    setAmpInit(true);
}

type AuthProps = { children?: React.ReactNode };

/** Bounded retry for the secure-config fetch that carries the feature switches. */
const SECURE_CONFIG_MAX_ATTEMPTS = 3;
const SECURE_CONFIG_RETRY_DELAY_MILLIS = 1500;
/** Longest the app shell waits for secure-config when no feature switches are cached. */
const SECURE_CONFIG_HOLD_MAX_MS = 10000;

//Cognito components
const CenteredBox: React.FC<PropsWithChildren<{}>> = ({ children }) => {
    return (
        <div className={styles.container}>
            <div className={styles.centeredBox}>{children}</div>
        </div>
    );
};

const cognitoAuthenticatorComponents = {
    Header,
    SignIn: {
        Header: SignInHeader,
        Footer: SignInFooter,
    },
    Footer,
};

interface CognitoFederatedLoginProps {
    onLogin: () => void;
    logoSrc?: string;
    idpDisplayName?: string;
}

const FedLoginBox: React.FC<CognitoFederatedLoginProps> = ({
    onLogin,
    logoSrc,
    idpDisplayName,
}) => {
    const { tokens } = useTheme();

    return (
        <>
            <div className={styles.container}>
                <div className={styles.centeredBox}>
                    <Heading level={3} padding={`${tokens.space.xl} ${tokens.space.xl} 0`}>
                        <img
                            style={{ width: "100%", maxWidth: "390px" }}
                            src={logoSrc || logoDarkImageSrc}
                            alt={`${vamsConfig.APP_NAME} Logo`}
                        />
                    </Heading>
                    <button
                        className={styles.button}
                        onClick={onLogin}
                        data-testid="federated-login-button"
                    >
                        Login with {idpButtonLabel(idpDisplayName)}
                    </button>
                </div>
            </div>
            <img
                alt=""
                aria-hidden="true"
                src={loginBgImageSrc}
                className={styles.loginBackground}
            />
        </>
    );
};

//External OAUTH components
let oauth2Client: OAuth2Client;

/**
 * The redirect_uri sent to the external OAuth IdP on both the authorize and the token request:
 * the page URL without its query string or hash route. The page to return to, hash route
 * included, is stored under OAUTH_RETURN_TO_KEY; `state` is an opaque random value.
 */
function getOAuthRedirectUri(): string {
    return window.location.origin + window.location.pathname;
}

/**
 * Gets the OAuth2Client instance for use by other modules
 * Returns null if not initialized
 */
export function getOAuth2Client(): OAuth2Client | null {
    return oauth2Client || null;
}

const LoginHeader: React.FC = () => {
    const { theme, setTheme } = useThemeSettings();
    return (
        <div id="loginHeaderWrapper">
            <TopNavigation
                identity={{
                    href: "/",
                    logo: {
                        src: logoWhite,
                        alt: vamsConfig.APP_NAME,
                    },
                }}
                utilities={[
                    {
                        type: "menu-dropdown",
                        text: "Settings",
                        disableUtilityCollapse: true,
                        iconName: "settings",
                        onItemClick: (e) => {
                            const id = e?.detail?.id;
                            if (id === "theme-light") setTheme("light");
                            if (id === "theme-dark") setTheme("dark");
                        },
                        items: [
                            {
                                id: "theme-light",
                                text: "Light Theme",
                                itemType: "checkbox",
                                checked: theme === "light",
                            },
                            {
                                id: "theme-dark",
                                text: "Dark Theme",
                                itemType: "checkbox",
                                checked: theme === "dark",
                            },
                        ],
                    },
                ]}
                i18nStrings={{
                    searchIconAriaLabel: "Search",
                    searchDismissIconAriaLabel: "Close search",
                    overflowMenuTriggerText: "More",
                }}
            />
        </div>
    );
};

const Auth: React.FC<AuthProps> = (props) => {
    //External Oauth Configuration Function
    function configureOAuthClient(config: Config) {
        if (
            config.externalOAuthIdpURL &&
            config.externalOAuthIdpClientId &&
            config.externalOAuthIdpTokenEndpoint &&
            config.externalOAuthIdpAuthorizationEndpoint &&
            config.externalOAuthIdpDiscoveryEndpoint &&
            config.externalOAuthIdpScope
        ) {
            oauth2Client = new OAuth2Client({
                server: config.externalOAuthIdpURL,
                clientId: config.externalOAuthIdpClientId,
                tokenEndpoint: config.externalOAuthIdpTokenEndpoint,
                authorizationEndpoint: config.externalOAuthIdpAuthorizationEndpoint,
                discoveryEndpoint: config.externalOAuthIdpDiscoveryEndpoint,
            });
            // Make OAuth2Client available to authTokenUtils
            setOAuth2ClientInstance(oauth2Client);
        } else {
            localStorage.setItem(
                "auth_error",
                "Failed to configure OAuthClient. Missing externalOAuthIdp values in config."
            );
            setauthError(localStorage.getItem("auth_error"));
        }
    }

    const { theme } = useThemeSettings();
    const [loginLogoSrc, setLoginLogoSrc] = useState(
        document.body.classList.contains("awsui-dark-mode") ? logoWhite : logoDarkImageSrc
    );

    // Watch for theme changes via body class mutation to keep logo in sync
    useEffect(() => {
        const updateLogo = () => {
            const isDark = document.body.classList.contains("awsui-dark-mode");
            setLoginLogoSrc(isDark ? logoWhite : logoDarkImageSrc);
        };
        updateLogo();
        const observer = new MutationObserver(updateLogo);
        observer.observe(document.body, { attributes: true, attributeFilter: ["class"] });
        return () => observer.disconnect();
    }, []);

    const [config, setConfig] = useState<Config | null>(appCache.getItem("config"));
    const [authError, setauthError] = useState<string | null>(() =>
        localStorage.getItem("auth_error")
    );
    const [sessionExpired, setSessionExpired] = useState<boolean>(
        () => localStorage.getItem(SESSION_EXPIRED_KEY) === "true"
    );
    // External OAuth: the user id claim an access token lacked, shown on the sign-in page.
    const [missingUserIdClaim, setMissingUserIdClaim] = useState<string | null>(() =>
        localStorage.getItem(MISSING_USER_ID_CLAIM_KEY)
    );
    // Set once a session ended for a missing user id claim, so a validation still in flight
    // does not mark the user signed in while the sign-out's redirect is pending.
    const externalSessionEndedRef = useRef(false);

    // Always the latest config, for async callbacks that must merge over current
    // state rather than the value captured when they started.
    const configRef = useRef(config);
    configRef.current = config;

    // Tracks whether secure-config has been fetched for the current login
    // session, so feature switches are refetched on every re-login instead of
    // being cached forever in localStorage.
    const secureConfigFetchedRef = useRef(false);

    // Attempt number for the secure-config fetch. Held in state, not a ref, so a
    // failed attempt actually schedules another effect run.
    const [secureConfigAttempt, setSecureConfigAttempt] = useState(0);

    // Set once the secure-config fetch has applied its feature switches, has given up after its
    // last attempt, or has run past SECURE_CONFIG_HOLD_MAX_MS. Until then a session with no
    // cached featuresEnabled holds the app shell.
    const [secureConfigSettled, setSecureConfigSettled] = useState(false);

    // The timer that bounds that hold. Started with the first fetch that finds no cached
    // switches, and cleared when the fetch settles.
    const secureConfigHoldTimerRef = useRef<ReturnType<typeof setTimeout>>();
    useEffect(() => {
        const holdTimer = secureConfigHoldTimerRef;
        return () => clearTimeout(holdTimer.current);
    }, []);

    // Tracks whether amplify-config has been re-fetched for this page load, so the
    // runtime Amplify/OAuth configuration is refreshed from the backend on every
    // reload (parallel to secure-config) instead of being served from the stale
    // localStorage cache until site data is cleared.
    const amplifyConfigFetchedRef = useRef(false);

    const [ampInit, setAmpInit] = useState(false);

    const [isLoggedIn, setisLoggedIn] = useState(false);
    const [isLoading, setIsLoading] = useState(false);

    // The app neither reads nor writes the browser asset store (localforage), so any records left
    // in it are cleared once per page load, for a signed-out visitor as for a signed-in session.
    useEffect(() => {
        void clearLocalStore();
    }, []);

    // TODO: Refactor how/when handleExternalOauthSignIn() & External OAuth Effects are called without needing to do this
    // This line in combination with the useEffect dependency allows for the useEffects to execute in the right order
    const [triggerExternalOAuth, setTriggerExternalOAuth] = useState(false);

    //External OAUTH Function
    //An access token without the configured user id claim opens no session (the API refuses it
    //on every request): sign out, clearing what was stored, and name the claim on the sign-in page.
    const endSessionForMissingUserIdClaim = (claim: string) => {
        externalSessionEndedRef.current = true;
        void signOutWithError(MISSING_USER_ID_CLAIM_KEY, claim);
        setMissingUserIdClaim(claim);
        setisLoggedIn(false);
        setIsLoading(false);
    };

    //Both Affect
    //Fetch && Setup Initial global configurations
    useEffect(() => {
        if (config) {
            // If config is an error object, don't process further — the error page will render
            if (config._configError) {
                return;
            }

            // Validate that config is a proper object with required fields
            // This prevents crashes from corrupted cache data (e.g., from interrupted API calls)
            // Note: region can be empty for external IDP configurations (no Cognito)
            if (typeof config !== "object" || Array.isArray(config) || !config.api) {
                console.error("Invalid config detected, clearing cache and refetching:", config);
                appCache.removeItem("config");
                setConfig(null);
                return;
            }

            //Set global variables for cognito mode or external OAUTH.
            //If config.config.cognitoUserPoolId is undefined or empty, then disable cognito and setup external oauth
            if (
                config.cognitoUserPoolId === undefined ||
                config.cognitoUserPoolId === "undefined" ||
                config.cognitoUserPoolId === ""
            ) {
                window.DISABLE_COGNITO = true;
                configureOAuthClient(config);
            } else {
                window.DISABLE_COGNITO = false;
            }

            // amplify-config carries this object only for a federated Cognito deployment.
            if (
                config.cognitoFederatedConfig !== null &&
                typeof config.cognitoFederatedConfig === "object"
            ) {
                window.COGNITO_FEDERATED = true;
            } else {
                window.COGNITO_FEDERATED = false;
            }

            //Configure Amplify
            configureAmplify(config, setAmpInit);

            //Refresh amplify-config from the backend once per page load even when a
            //cached config exists, so a changed runtime configuration (Cognito pool,
            //OAuth endpoints, IDP settings) is picked up on reload instead of serving
            //the stale cache until site data is cleared. Mirrors the secure-config
            //refetch. The cached config above still drives the synchronous first render.
            if (!amplifyConfigFetchedRef.current) {
                amplifyConfigFetchedRef.current = true;
                getAmplifyConfig().then((fetchedConfig) => {
                    if (
                        fetchedConfig &&
                        typeof fetchedConfig === "object" &&
                        !Array.isArray(fetchedConfig) &&
                        !fetchedConfig._configError &&
                        fetchedConfig.api
                    ) {
                        // Merge fresh amplify-config over the CURRENT config, not the one
                        // captured when this fetch started, so secure-config-derived fields
                        // (featuresEnabled, etc.) that landed meanwhile are preserved. Only
                        // re-render/reconfigure if something changed.
                        const latest = configRef.current;
                        const merged = { ...latest, ...fetchedConfig };
                        if (JSON.stringify(merged) !== JSON.stringify(latest)) {
                            appCache.setItem("config", merged);
                            // External OAuth: a session signed in on the cached config keeps the
                            // user id claim the backend now names, so the web app and the API
                            // agree on the user, or ends when its token lacks that claim.
                            if (window.DISABLE_COGNITO) {
                                const missingClaim = syncStoredExternalOAuthUser();
                                if (missingClaim) {
                                    endSessionForMissingUserIdClaim(missingClaim);
                                    return;
                                }
                            }
                            setConfig(merged);
                        }
                    } else {
                        // Fetch failed or returned invalid data: keep using the cached
                        // config (it rendered fine) rather than breaking the page.
                        console.error("Failed to refresh amplify-config:", fetchedConfig);
                    }
                });
            }
        } else {
            getAmplifyConfig().then(async (fetchedConfig) => {
                amplifyConfigFetchedRef.current = true;
                // Check if getAmplifyConfig returned an error object
                if (fetchedConfig?._configError) {
                    setConfig(fetchedConfig);
                    return;
                }
                // Validate we got a proper config with required fields
                if (
                    fetchedConfig &&
                    typeof fetchedConfig === "object" &&
                    !Array.isArray(fetchedConfig) &&
                    fetchedConfig.api
                ) {
                    appCache.setItem("config", fetchedConfig);
                    setConfig(fetchedConfig);
                } else {
                    console.error("Failed to fetch valid config from API:", fetchedConfig);
                    setConfig({
                        _configError: true,
                        _errorMessage:
                            "The API returned a configuration response but it is missing required fields (e.g., 'api' endpoint).",
                    } as Config);
                }
            });
        }
    }, [ampInit, config, setConfig]);

    //Both Effect
    //Auth session checks
    useEffect(() => {
        if (!ampInit) return;

        getCurrentUser()
            .then((currentUser) => {
                if (!localStorage.getItem("user")) {
                    // No valid user session state
                    signOut()
                        .then(() => {
                            console.log("User signed out - invalid session state");
                        })
                        .catch((error) => {
                            console.log("User sign out error - invalid session state", error);
                        });
                    setisLoggedIn(false);
                    resetSession();
                }
            })
            .catch((error) => {});
    }, [ampInit]);

    //External OAUTH Effect
    //Set user session once oauth access key login confirmed, start refresh interval
    useEffect(() => {
        if (window.DISABLE_COGNITO === true) {
            // If an OAuth2 authorization-code redirect is in flight (state + verifier present
            // but the token has not been exchanged yet), defer to the code-exchange effect
            // below — do NOT run page-load validation or toggle loading here, or we would race
            // the login callback and flash the login screen mid-redirect.
            const codeExchangePending =
                !getExternalOAuth2Token().accessToken &&
                !!localStorage.getItem(OAUTH_STATE_KEY) &&
                !!localStorage.getItem(OAUTH_CODE_VERIFIER_KEY) &&
                isOAuthCallback(document.location.href);
            if (codeExchangePending) {
                return;
            }
            setIsLoading(true);
            ensureValidSession().then((valid) => {
                if (externalSessionEndedRef.current) {
                    return;
                }
                if (valid) {
                    // The stored token must carry the configured user id claim as well.
                    const missingClaim = syncStoredExternalOAuthUser();
                    if (missingClaim) {
                        endSessionForMissingUserIdClaim(missingClaim);
                        return;
                    }
                    setisLoggedIn(true);
                } else {
                    setisLoggedIn(false);
                    resetSession();
                    // A refresh refused for a missing user id claim records it (authTokenUtils).
                    setMissingUserIdClaim(localStorage.getItem(MISSING_USER_ID_CLAIM_KEY));
                }
                setIsLoading(false);
            });
        }
    }, [triggerExternalOAuth]); // triggerExternalOAuth dependency is needed to for the useEffect to execute in the right order

    //Cognito Effect
    // Sets the user on login/logout (Authenticator UI Callbacks)
    useEffect(() => {
        if (!ampInit) return;

        if (window.DISABLE_COGNITO === false) {
            const amplifyHubLIstener = Hub.listen("auth", ({ payload }) => {
                switch (payload.event) {
                    case "signedIn":
                        getCurrentUser().then((user) => {
                            localStorage.setItem(
                                "user",
                                JSON.stringify({ username: user.username })
                            );
                            setisLoggedIn(true);
                        });
                        break;
                    case "signedOut":
                        setisLoggedIn(false);
                        resetSession();
                        break;
                }
            });

            //Validate the session on page load (refresh-token-aware) before deeming the
            //user logged in, so a reload with a dead session lands on the login screen
            //instead of a broken "logged-in" app whose API calls all 403. Only ever sets
            //logged-in on success — never forces logged-out here, so a fresh login arriving
            //via the Hub "signedIn" event (incl. the federated redirect-back) is not fought.
            ensureValidSession().then((valid) => {
                if (!valid) {
                    return; // no valid session yet → leave default; login screen shows
                }
                getCurrentUser()
                    .then((currentUser) => {
                        localStorage.setItem(
                            "user",
                            JSON.stringify({ username: currentUser.username })
                        );
                        setisLoggedIn(true);
                    })
                    .catch((error) => console.log("Cognito Page Load - Not signed in... ", error));
            });

            return amplifyHubLIstener;
        }
    }, [ampInit]);

    //External OAUTH Effect
    //Try to get access token at this point after redirect
    useEffect(() => {
        if (window.DISABLE_COGNITO === true) {
            // Try request access token
            const accessToken = getExternalOAuth2Token().accessToken;
            if (accessToken) {
                //already have access token, accessToken
                return;
            }

            const storedState = localStorage.getItem(OAUTH_STATE_KEY);
            const codeVerifier = localStorage.getItem(OAUTH_CODE_VERIFIER_KEY);
            if (!storedState || !codeVerifier) {
                // no state or code_verifier in local storage
                return;
            }
            if (!isOAuthCallback(document.location.href)) {
                // A sign-in left at the IdP (or that never reached it): drop its values and show
                // the sign-in page, rather than reading this load as a callback that failed.
                clearOAuthSignInState();
                return;
            }
            const returnTo = localStorage.getItem(OAUTH_RETURN_TO_KEY);

            // request access token
            setIsLoading(true);

            // The callback must carry back exactly the state this browser sent.
            if (getReturnedOAuthState(document.location.href) !== storedState) {
                console.error("External OAuth callback state does not match the sign-in attempt");
                clearOAuthSignInState();
                void signOutWithError("auth_error", "Failed to get access token");
                return;
            }

            const redirectUri = getOAuthRedirectUri();

            oauth2Client.authorizationCode
                .getTokenFromCodeRedirect(document.location.toString(), {
                    redirectUri,
                    state: storedState,
                    codeVerifier,
                })
                .then((oauth2Token) => {
                    // The attempt's values are used once
                    clearOAuthSignInState();
                    setExternalOauthLoginAndRefreshTimer(oauth2Token);
                    oauthNavigation.goTo(getSameOriginReturnUrl(returnTo, redirectUri));
                })
                .catch((error) => {
                    console.error(error);
                    clearOAuthSignInState();
                    if (error instanceof MissingUserIdClaimError) {
                        endSessionForMissingUserIdClaim(error.claim);
                        return;
                    }
                    void signOutWithError("auth_error", "Failed to get access token"); // Catching error when redirect code is missing and start new sign in process.
                });
        }
    }, [triggerExternalOAuth]); // triggerExternalOAuth dependency is needed to for the useEffect to execute in the right order

    //Both Effect
    //Once logged in, get/set other configuration and profile information
    useEffect(() => {
        //Secure Config Fetch - refetch once per login session so feature switches
        //and deployment settings pick up backend changes (previously these were
        //cached in localStorage forever until a full site-data reset).
        if (config && !config._configError && isLoggedIn && !secureConfigFetchedRef.current) {
            secureConfigFetchedRef.current = true;
            const switchesCached =
                configRef.current?.featuresEnabled !== undefined &&
                configRef.current?.featuresEnabled !== null;
            if (!switchesCached && secureConfigHoldTimerRef.current === undefined) {
                // A slow or unanswered request ends the hold after the bound; the switches still
                // apply if a later attempt returns them.
                secureConfigHoldTimerRef.current = setTimeout(
                    () => setSecureConfigSettled(true),
                    SECURE_CONFIG_HOLD_MAX_MS
                );
            }
            getSecureConfig()
                .then((value) => {
                    // A new object, not a mutation of the current one: re-setting the same
                    // reference makes React bail out of the render, leaving every mounted
                    // consumer of featuresEnabled on its pre-fetch reading.
                    // featuresEnabled is normalized to a string array so the many
                    // config.featuresEnabled.includes(...) consumers cannot crash if the API
                    // returns a non-array (e.g. a boolean or comma-separated string).
                    const withSecureConfig = {
                        ...configRef.current,
                        featuresEnabled: normalizeFeaturesEnabled(value.featuresEnabled),
                        locationServiceApiUrl: value.locationServiceApiUrl,
                        webDeployedUrl: value.webDeployedUrl || "",
                        assetCapabilities: normalizeAssetCapabilities(value.assetCapabilities),
                        runtimeBucketRegions: Array.isArray(value.runtimeBucketRegions)
                            ? value.runtimeBucketRegions
                            : [],
                    } as Config;
                    appCache.setItem("config", withSecureConfig);
                    setConfig(withSecureConfig);
                    clearTimeout(secureConfigHoldTimerRef.current);
                    setSecureConfigSettled(true);
                })
                .catch((error: Error) => {
                    console.error("Error getting secure-config:", error.message);

                    // Retry: a single transient failure would otherwise hold the app on its
                    // no-features configuration for the whole session. Clearing the ref alone
                    // is not enough — nothing in the dependency list would change, so the
                    // attempt counter (state) is what schedules the next run.
                    secureConfigFetchedRef.current = false;
                    if (secureConfigAttempt + 1 < SECURE_CONFIG_MAX_ATTEMPTS) {
                        const retry = () => setSecureConfigAttempt((attempt) => attempt + 1);
                        setTimeout(retry, SECURE_CONFIG_RETRY_DELAY_MILLIS);
                    } else {
                        console.error(
                            "secure-config could not be loaded after",
                            SECURE_CONFIG_MAX_ATTEMPTS,
                            "attempts; feature-gated functionality stays disabled until the page is reloaded"
                        );
                        clearTimeout(secureConfigHoldTimerRef.current);
                        setSecureConfigSettled(true);
                    }
                });
            console.log("Fetched secure config");
        }

        //Hit login profile end-point to fetch and update latest backend login profiles
        //This could also update roles behind the scenes if configured to synchronize with external systems
        let loginProfile = appCache.getItem("loginProfile");
        if (isLoggedIn && !loginProfile) {
            const user = JSON.parse(localStorage.getItem("user")!);
            fetchLoginProfile({ username: user.username })
                .then((result) => {
                    if (result[0] === true && result[1]?.userId) {
                        loginProfile = {};
                        loginProfile.userId = result[1].userId;
                        loginProfile.email = result[1].email;
                        appCache.setItem("loginProfile", loginProfile);
                    }
                })
                .catch((error: Error) => {
                    console.error("Error getting login-profile:", error.message);
                });
            console.log("Pinged LoginProfile API");
        }
        if (isLoggedIn) setIsLoading(false); // if logged in, can deem that the loading is complete
    }, [config, isLoggedIn, secureConfigAttempt]);

    //Both Effect
    //Once logged in, fetch and cache the API routes the user is authorized to
    //call, and renew the cache while the session is active. The cached list feeds
    //isApiRouteAllowed (common/constants/authRoutes.ts), which API Key Management
    //(pages/auth/ApiKeys.tsx) uses to choose between admin and self-service mode and
    //the navigation uses for links gated on an API route (requiresApiRoute). The cache
    //key, the cached shape and the TTL must not change without updating those.
    useEffect(() => {
        if (!isLoggedIn) {
            return;
        }

        const refreshAllowedApiRoutes = () => {
            fetchAllowedApiRoutes()
                .then((result) => {
                    if (result[0] === true && result[1]?.routes) {
                        cacheAllowedApiRoutes(result[1]);
                        console.log("Cached allowed API routes");
                    }
                })
                .catch((error: Error) => {
                    console.error("Error getting allowed API routes:", error.message);
                });
        };

        // Fetch on every load, even with a fresh cached copy: that copy may expire long before
        // a renewal timer started now would fire. Renewing at half the TTL keeps the cache from
        // expiring between renewals.
        refreshAllowedApiRoutes();
        const renewInterval = setInterval(
            refreshAllowedApiRoutes,
            ALLOWED_API_ROUTES_CACHE_TTL_MILLIS / 2
        );
        return () => clearInterval(renewInterval);
    }, [isLoggedIn]);

    //Both Effect
    //Schedule the expiry-aligned refresh timer and revalidate on focus/visibility
    //(covers timer throttling during sleep or backgrounded tabs). One scheduler for
    //all login routes; torn down on logout/unmount.
    useEffect(() => {
        if (!isLoggedIn) {
            return;
        }
        void scheduleExpiryTimer();
        const unregister = registerFocusRevalidation();
        return () => {
            unregister();
            clearExpiryTimer();
        };
    }, [isLoggedIn]);

    //Both Effect
    //After a (re-)login, restore the route the user was on when their session expired
    //and clear the expired flag/message. Works for both modes via HashRouter.
    useEffect(() => {
        if (!isLoggedIn) {
            return;
        }
        const returnTo = localStorage.getItem(SESSION_RETURN_TO_KEY);
        if (returnTo) {
            localStorage.removeItem(SESSION_RETURN_TO_KEY);
            window.location.hash = returnTo;
        }
        localStorage.removeItem(SESSION_EXPIRED_KEY);
        if (sessionExpired) {
            setSessionExpired(false);
        }
    }, [isLoggedIn, sessionExpired]);

    //External OAUTH Function for handling sign-in
    const handleExternalOauthSignIn = async (require_mfa = false) => {
        // Sign in
        setIsLoading(true);

        // Check if access token or refresh token still valid
        // ( This check is needed in case the oauth2_token wasnt cleaned up properly / still exists when clicking login button )
        const [accessTokenValid, refreshTokenValid] = externalTokenValidation();
        if (accessTokenValid) {
            // Access token still valid, continue login process
            setTriggerExternalOAuth(true);
            return;
        }

        // If access token not valid but refresh token exists, attempt to refresh the token
        if (refreshTokenValid) {
            try {
                const oauth2TokenResponse = await oauth2Client.refreshToken(
                    getExternalOAuth2Token()
                );
                setExternalOauthLoginAndRefreshTimer(oauth2TokenResponse); // Set when previous line is successful
                setTriggerExternalOAuth(true); // Access token is now valid, continue login process
                return;
            } catch (error) {
                if (error instanceof MissingUserIdClaimError) {
                    endSessionForMissingUserIdClaim(error.claim);
                    return;
                }
                // Failed to refresh the token (possibly invalid tokens or refresh token expired), continue on
                console.error("refreshtoken error: ", error);
            }
        }

        // Start oauth2 flow from the beginning if attempts above failed or access token doesnt exist

        // Clear existing auth related items in localstorage
        // This is needed in case previous user session wasnt cleaned up properly / still exists when clicking login button
        resetSession();

        // An opaque state per attempt (RFC 6749 section 10.12). The page to return to is stored
        // on its own: an IdP that does not percent-encode state would cut a URL in it at `#`.
        const state = generateOAuthState();
        localStorage.setItem(OAUTH_STATE_KEY, state);
        localStorage.setItem(OAUTH_RETURN_TO_KEY, document.location.href);

        // This generates a security code that must be passed to the various steps.
        // This is used for 'PKCE' which is an advanced security feature.
        const codeVerifier = await generateCodeVerifier();
        localStorage.setItem(OAUTH_CODE_VERIFIER_KEY, codeVerifier);

        try {
            if (config && config.externalOAuthIdpScope && config.externalOAuthIdpScopeMfa) {
                // Start oauth2 flow
                const authorizeUri = await oauth2Client.authorizationCode.getAuthorizeUri({
                    redirectUri: getOAuthRedirectUri(),
                    state,
                    codeVerifier,
                    scope: [
                        require_mfa
                            ? config.externalOAuthIdpScope + " " + config.externalOAuthIdpScopeMfa
                            : config.externalOAuthIdpScope,
                    ],
                });

                document.location = authorizeUri;
            } else {
                clearOAuthSignInState();
                localStorage.setItem(
                    "auth_error",
                    "Failed to initialize authorization flow. Missing scope or mfa scope in config."
                );
                setauthError(localStorage.getItem("auth_error"));
            }
        } catch (error) {
            clearOAuthSignInState();
            localStorage.setItem("auth_error", "Failed to initialize authorization flow.");
            setauthError(localStorage.getItem("auth_error"));
        }
    };

    //Initial loading screen when going through config init
    if (config === null) {
        return (
            <CenteredBox>
                <p className="explanation">One moment please ...</p>
            </CenteredBox>
        );
    }

    // Show error page if config failed to load
    if (config._configError) {
        return (
            <div
                className={styles.loginPage}
                style={{ display: "flex", flexDirection: "column", minHeight: "100vh" }}
            >
                <LoginHeader />
                <div
                    style={{
                        flex: 1,
                        display: "flex",
                        alignItems: "flex-start",
                        justifyContent: "center",
                        paddingTop: "5vh",
                    }}
                >
                    <div className={styles.container}>
                        <div className={styles.centeredBox}>
                            <Heading level={3}>
                                <img
                                    style={{ width: "100%", maxWidth: "390px" }}
                                    src={loginLogoSrc}
                                    alt={`${vamsConfig.APP_NAME} Logo`}
                                />
                            </Heading>
                            <Alert
                                type="error"
                                statusIconAriaLabel="Error"
                                header="Configuration Error"
                            >
                                {config._errorMessage || "Failed to load VAMS configuration."}
                                <br />
                                <br />
                                <strong>Possible causes:</strong>
                                <ul style={{ margin: "8px 0", paddingLeft: "20px" }}>
                                    <li>The backend API is not responding</li>
                                    <li>
                                        The API refused the request (HTTP 403): the deployment
                                        accepts only some network addresses, or a firewall rule
                                        blocked the request
                                    </li>
                                    <li>Network connectivity issues</li>
                                    <li>The page was reloaded during initialization</li>
                                </ul>
                                <strong>Try:</strong>
                                <ul style={{ margin: "8px 0", paddingLeft: "20px" }}>
                                    <li>Refreshing the page</li>
                                    <li>Clearing your browser cache and cookies</li>
                                    <li>Contacting your administrator if the issue persists</li>
                                </ul>
                            </Alert>
                            <Box padding={{ top: "l" }}>
                                <Button
                                    variant="primary"
                                    onClick={() => {
                                        // Clear the cached config and reload
                                        appCache.removeItem("config");
                                        window.location.reload();
                                    }}
                                >
                                    Retry
                                </Button>
                            </Box>
                        </div>
                    </div>
                    <img
                        alt=""
                        aria-hidden="true"
                        src={loginBgImageSrc}
                        className={styles.loginBackground}
                    />
                </div>
                <PageFooter />
            </div>
        );
    }

    // Wait for Amplify to initialize
    if (!ampInit) {
        return (
            <CenteredBox>
                <p className="explanation">One moment please ...</p>
            </CenteredBox>
        );
    }

    //Show loading after login (mostly for External OAUTH Process)
    if (isLoading) {
        return <LoadingScreen />;
    }

    //External OAUTH Login Page Return
    if (window.DISABLE_COGNITO === true && !isLoggedIn && ampInit) {
        return (
            <div
                className={styles.loginPage}
                style={{ display: "flex", flexDirection: "column", minHeight: "100vh" }}
            >
                <LoginHeader />
                <GlobalHeader authorizationHeader={true} />
                <div
                    style={{
                        flex: 1,
                        display: "flex",
                        alignItems: "flex-start",
                        justifyContent: "center",
                        paddingTop: "5vh",
                    }}
                >
                    <div className={styles.container}>
                        <div className={styles.centeredBox}>
                            <Heading level={3}>
                                <img
                                    style={{ width: "100%", maxWidth: "390px" }}
                                    src={loginLogoSrc}
                                    alt={`${vamsConfig.APP_NAME} Logo`}
                                />
                            </Heading>
                            <Box padding={{ top: "l" }}>
                                <SpaceBetween direction="vertical" size="s" alignItems="center">
                                    <Button
                                        variant="primary"
                                        onClick={() => handleExternalOauthSignIn()}
                                    >
                                        Log in with{" "}
                                        {idpButtonLabel(config.externalOAuthIdpDisplayName)}
                                    </Button>
                                    {config.externalOAuthIdpScopeMfa &&
                                    config.externalOAuthIdpScopeMfa !== "undefined" &&
                                    config.externalOAuthIdpScopeMfa.trim() !== "" ? (
                                        <>
                                            <Box fontWeight="normal">
                                                <span>or</span>
                                            </Box>
                                            <Button
                                                variant="normal"
                                                onClick={() => handleExternalOauthSignIn(true)}
                                            >
                                                Log in with MFA
                                            </Button>
                                        </>
                                    ) : null}
                                </SpaceBetween>
                            </Box>
                        </div>
                        {missingUserIdClaim ? (
                            <div className={styles.alertError}>
                                <Alert
                                    type="error"
                                    statusIconAriaLabel="Error"
                                    header="Sign-in failed"
                                >
                                    {`The identity provider's access token has no "${missingUserIdClaim}" claim, which this deployment uses as the user id. Contact your administrator.`}
                                </Alert>
                            </div>
                        ) : sessionExpired ? (
                            <div className={styles.alertError}>
                                <Alert
                                    type="warning"
                                    statusIconAriaLabel="Warning"
                                    header="Session expired"
                                >
                                    Your session expired. Please sign in again to continue.
                                </Alert>
                            </div>
                        ) : authError ? (
                            <div className={styles.alertError}>
                                <Alert type="error" statusIconAriaLabel="Error" header="Error">
                                    Failed to login or session timed out. Please try again.
                                </Alert>
                            </div>
                        ) : null}
                    </div>
                    <img
                        alt=""
                        aria-hidden="true"
                        src={loginBgImageSrc}
                        className={styles.loginBackground}
                    />
                </div>
                <PageFooter />
            </div>
        );
    }

    //Cognito Login Page Return
    if (window.DISABLE_COGNITO === false && !isLoggedIn && ampInit) {
        if (window.COGNITO_FEDERATED === false) {
            //Non-federated login
            return (
                <div
                    className={styles.loginPage}
                    style={{ display: "flex", flexDirection: "column", minHeight: "100vh" }}
                >
                    <LoginHeader />
                    <GlobalHeader authorizationHeader={true} />
                    <div
                        style={{
                            flex: 1,
                            display: "flex",
                            flexDirection: "column",
                            justifyContent: "flex-start",
                            alignItems: "center",
                            paddingTop: "5vh",
                        }}
                    >
                        {sessionExpired ? (
                            <Box padding={{ bottom: "m" }}>
                                <Alert
                                    type="warning"
                                    statusIconAriaLabel="Warning"
                                    header="Session expired"
                                >
                                    Your session expired. Please sign in again to continue.
                                </Alert>
                            </Box>
                        ) : null}
                        <Authenticator
                            components={cognitoAuthenticatorComponents}
                            loginMechanisms={["username"]}
                            hideSignUp={true}
                        />
                    </div>
                    <PageFooter />
                </div>
            );
        } else {
            //Federated Login
            return (
                <div
                    className={styles.loginPage}
                    style={{ display: "flex", flexDirection: "column", minHeight: "100vh" }}
                >
                    <LoginHeader />
                    <GlobalHeader authorizationHeader={true} />
                    <div
                        style={{
                            flex: 1,
                            display: "flex",
                            flexDirection: "column",
                            alignItems: "center",
                            justifyContent: "center",
                        }}
                    >
                        {sessionExpired ? (
                            <Box padding={{ bottom: "m" }}>
                                <Alert
                                    type="warning"
                                    statusIconAriaLabel="Warning"
                                    header="Session expired"
                                >
                                    Your session expired. Please sign in again to continue.
                                </Alert>
                            </Box>
                        ) : null}
                        <FedLoginBox
                            logoSrc={loginLogoSrc}
                            idpDisplayName={config.cognitoFederatedConfig?.idpDisplayName}
                            onLogin={() =>
                                signInWithRedirect({
                                    provider: {
                                        custom:
                                            config.cognitoFederatedConfig
                                                ?.customFederatedIdentityProviderName || "",
                                    },
                                })
                            }
                        />
                    </div>
                    <PageFooter />
                </div>
            );
        }
    }

    //Show rest of app, we are all logged in.
    if (isLoggedIn && ampInit) {
        // Pages and the viewer registry read the feature switches once, when they mount. Without
        // cached switches (every sign-out clears them) the shell waits for secure-config to settle,
        // at most SECURE_CONFIG_HOLD_MAX_MS, below the deployment banner.
        const featureSwitchesCached =
            config?.featuresEnabled !== undefined && config?.featuresEnabled !== null;
        if (!featureSwitchesCached && !secureConfigSettled) {
            return (
                <>
                    <GlobalHeader authorizationHeader={false} />
                    <LoadingScreen />
                </>
            );
        }
        return (
            <>
                <GlobalHeader authorizationHeader={false} />
                {/* Guards the shell itself (top navigation, router, footer). routes.tsx has a
                    second boundary around each page, so a page error stays inside the layout. */}
                <ErrorBoundary componentName="The application">
                    {/* The children element is created once by index.tsx, so a config change reaches
                        mounted consumers (the side navigation's feature-gated sections) only through
                        this context, not through the re-render of Auth itself. */}
                    <RuntimeConfigContext.Provider value={config}>
                        <Suspense
                            fallback={<LoadingScreen slowNoticeAfterMs={APP_LOAD_SLOW_NOTICE_MS} />}
                        >
                            {props.children}
                        </Suspense>
                    </RuntimeConfigContext.Provider>
                </ErrorBoundary>
            </>
        );
    }

    //Blank return if other options not available (fallback)
    console.log("Auth.tsx Error - No Valid Workflow Detected");
    return <></>;
};

/////////////////////////////////////////////////
//External OAUTH Helper Functions
const parseJwt = (
    accessToken: string
): {
    sub: string;
} => {
    let jsonPayload = "{}";
    const base64Url = accessToken.split(".")[1];
    if (base64Url) {
        const base64 = base64Url.replace(/-/g, "+").replace(/_/g, "/");
        jsonPayload = decodeURIComponent(
            window
                .atob(base64)
                .split("")
                .map(function (c) {
                    return "%" + ("00" + c.charCodeAt(0).toString(16)).slice(-2);
                })
                .join("")
        );
    }

    return JSON.parse(jsonPayload);
};

const signOutWithError = async (key = "auth_error", value = "Unauthorized") => {
    // Amplify revokes the refresh token from the stored tokens, so it runs before any clear.
    await revokeSession();
    clearStoredSession();
    localStorage.setItem(key, value);
    await clearLocalStore();
    window.location.href = "/";
};

const resetSession = () => {
    localStorage.removeItem("oauth2_token");
    localStorage.removeItem("user");
    localStorage.removeItem("email");
    appCache.removeItem("loginProfile");
    appCache.removeItem(ALLOWED_API_ROUTES_CACHE_KEY);
};

// Re-derives the stored user from the stored access token with the cached config's user id
// claim. A changed user drops the cached login profile, which the profile effect then fetches
// again for the new id. Returns the claim when the token lacks it, else null.
const syncStoredExternalOAuthUser = (): string | null => {
    try {
        if (syncExternalOAuthUser()) {
            appCache.removeItem("loginProfile");
        }
        return null;
    } catch (error) {
        if (error instanceof MissingUserIdClaimError) {
            return error.claim;
        }
        // A stored token that cannot be decoded is left to the session validation and the API.
        // A fixed message: a decoding error can quote the token's payload.
        console.error("The stored access token could not be decoded.");
        return null;
    }
};

// Wrapper for setExternalOauth2Token that also handles timer restart and error clearing
// This function should be used within Auth.tsx for login flows
const setExternalOauthLoginAndRefreshTimer = (oauth2Token: OAuth2Token) => {
    setExternalOauth2Token(oauth2Token); // Use utility function
    clearPreviousLoginErrors(); // Can remove old login errors since have token
    void scheduleExpiryTimer(); // Align refresh timer to the new token's expiry
};

function clearPreviousLoginErrors() {
    localStorage.removeItem("auth_error");
    localStorage.removeItem(MISSING_USER_ID_CLAIM_KEY);
}

export default Auth;
