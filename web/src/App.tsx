/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useEffect, useRef, useState } from "react";
import HashLocationSync from "./layout/HashLocationSync";
import ReactDOM from "react-dom";
import { appCache } from "./services/appCache";
import { HashRouter } from "react-router-dom";
import { TopNavigation } from "@cloudscape-design/components";
import { AppRoutes } from "./routes";
import logoWhite from "./resources/img/logo_white.png";
import "@aws-amplify/ui-react/styles.css";
import { useThemeSettings } from "./hooks/useThemeSettings";
import { PageFooter } from "./authenticator/Footer";
import config from "./config";
import { QueryClientProvider } from "@tanstack/react-query";
import { createAppQueryClient } from "./utils/queryRetry";
import { useFeaturesEnabled } from "./context/RuntimeConfigContext";
import { featuresEnabled } from "./common/constants/featuresEnabled";
import { initTransfers, useTransferSnapshot } from "./transfers";
import { useDownloadSnapshot } from "./transfers/downloads";
import { TransferPanel, transferUtility } from "./transfers/TransferPanel";
import { useReloadPrompt } from "./transfers/reloadResume";
import { ToastProvider } from "./features/orchestration/components/ToastProvider";
import {
    PAGE_ITEM_ID_PREFIX,
    SIGN_OUT_ITEM_ID,
    useProfileMenuItems,
} from "./layout/useProfileMenuItems";
import {
    clearLocalStore,
    clearStoredSession,
    navigation,
    revokeSession,
    runSignOutHooks,
} from "./utils/sessionManager";

const queryClient = createAppQueryClient();

const HeaderPortal = ({ children }: { children: any }) => {
    const domNode = document.querySelector("#headerWrapper");
    return ReactDOM.createPortal(children, domNode as Element);
};

function App() {
    const { theme, setTheme } = useThemeSettings();
    const [navigationOpen, setNavigationOpen] = useState(true);
    const [transfersOpen, setTransfersOpen] = useState(false);
    const transfersEnabled = useFeaturesEnabled().includes(featuresEnabled.UPLOADSESSIONS);
    const transferSnapshot = useTransferSnapshot();
    const downloadSnapshot = useDownloadSnapshot();
    // Downloads are tracked whatever the upload switch says, so the button shows for them too.
    const showTransfers = transfersEnabled || downloadSnapshot.items.length > 0;
    const transferButton = showTransfers
        ? transferUtility(
              transferSnapshot,
              transfersOpen,
              () => setTransfersOpen((open) => !open),
              downloadSnapshot
          )
        : null;

    useEffect(() => {
        if (transfersEnabled) void initTransfers();
    }, [transfersEnabled]);

    // After a reload stopped uploads, open the Transfers panel once so its prompt is seen (#1528).
    const reloadPrompt = useReloadPrompt();
    const reloadPanelShown = useRef(false);
    useEffect(() => {
        if (reloadPanelShown.current || !transfersEnabled) return;
        if (reloadPrompt.needsAccess.length + reloadPrompt.needsFiles.length === 0) return;
        reloadPanelShown.current = true;
        setTransfersOpen(true);
    }, [reloadPrompt, transfersEnabled]);

    const user = localStorage.getItem("user")
        ? JSON.parse(localStorage.getItem("user") as string)
        : undefined;

    useEffect(() => {
        const cachedNavigationOpen = appCache.getItem("navigationOpen");
        if (cachedNavigationOpen !== undefined && cachedNavigationOpen !== null) {
            setNavigationOpen(cachedNavigationOpen);
        }
    }, []);

    useEffect(() => {
        const cachedNavigationOpen = appCache.getItem("navigationOpen");
        if (
            navigationOpen !== cachedNavigationOpen &&
            cachedNavigationOpen !== undefined &&
            cachedNavigationOpen !== null
        ) {
            appCache.setItem("navigationOpen", navigationOpen);
            console.log("set navigation open in cache ", navigationOpen);
        }
    }, [navigationOpen]);

    const menuText = user?.username;
    // The user's own pages (navigation registry, `placement: "profile"`) the API allowed, then
    // Sign out. Page items are links: following one navigates the hash router.
    const profileMenuItems = useProfileMenuItems();

    const signOut = async () => {
        // Amplify revokes the refresh token from the stored tokens, so it runs before any clear.
        await revokeSession();
        await runSignOutHooks();
        clearStoredSession();
        await clearLocalStore();
        navigation.redirectToLogin();
    };

    return (
        <QueryClientProvider client={queryClient}>
            {/* Toast notifications for the orchestration module. Mounted here so every page and
                wizard shares one stack — a toast raised while navigating is not lost with the
                unmounting page. */}
            <ToastProvider>
                <HeaderPortal>
                    <TopNavigation
                        identity={{
                            href: "#/",
                            logo: {
                                src: logoWhite,
                                alt: config.APP_NAME,
                            },
                        }}
                        utilities={[
                            ...(transferButton ? [transferButton] : []),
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
                            {
                                type: "menu-dropdown",
                                text: menuText,
                                description: menuText,
                                iconName: "user-profile",
                                // Without a user name the trigger shows only the icon, so it
                                // still needs a name for assistive technologies.
                                ariaLabel: menuText ? undefined : "Profile menu",
                                onItemClick: (e) => {
                                    const id = e?.detail?.id;
                                    if (id === SIGN_OUT_ITEM_ID) void signOut();
                                    // A page item's id names the route it opens.
                                    else if (id?.startsWith(PAGE_ITEM_ID_PREFIX))
                                        window.location.hash = id.slice(PAGE_ITEM_ID_PREFIX.length);
                                },
                                items: profileMenuItems,
                            },
                        ]}
                        i18nStrings={{
                            searchIconAriaLabel: "Search",
                            searchDismissIconAriaLabel: "Close search",
                            overflowMenuTriggerText: "More",
                        }}
                    />
                    {showTransfers && (
                        <TransferPanel
                            open={transfersOpen}
                            onClose={() => setTransfersOpen(false)}
                        />
                    )}
                </HeaderPortal>
                <HashRouter>
                    <HashLocationSync />
                    <AppRoutes
                        navigationOpen={navigationOpen}
                        user={user}
                        setNavigationOpen={setNavigationOpen}
                    />
                </HashRouter>
                <PageFooter showVersion={true} />
            </ToastProvider>
        </QueryClientProvider>
    );
}

export default App;
