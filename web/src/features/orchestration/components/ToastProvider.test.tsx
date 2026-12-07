/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen, act, fireEvent, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ToastProvider, useToast, toastErrorMessage } from "./ToastProvider";

/** Minimal harness: buttons that raise each variant so the rendered stack can be asserted. */
const Raiser: React.FC<{ duration?: number }> = ({ duration }) => {
    const toast = useToast();
    return (
        <>
            <button onClick={() => toast.error("Archive failed", { description: "403 Forbidden" })}>
                raise-error
            </button>
            <button onClick={() => toast.success("Archived", { duration })}>raise-success</button>
            <button onClick={() => toast.warning("Saved with warnings")}>raise-warning</button>
            <button onClick={() => toast.info("Heads up")}>raise-info</button>
            <button onClick={() => toast.dismissAll()}>dismiss-all</button>
        </>
    );
};

const renderWithProvider = (ui: React.ReactNode) => render(<ToastProvider>{ui}</ToastProvider>);

describe("ToastProvider", () => {
    afterEach(() => {
        jest.useRealTimers();
    });

    it("renders nothing until a toast is raised", () => {
        renderWithProvider(<Raiser />);
        expect(screen.queryByRole("alert")).not.toBeInTheDocument();
        expect(screen.queryByRole("status")).not.toBeInTheDocument();
    });

    it("shows an error with its description and uses role=alert for assertive delivery", async () => {
        renderWithProvider(<Raiser />);
        await userEvent.click(screen.getByText("raise-error"));

        const toast = screen.getByRole("alert");
        expect(toast).toHaveTextContent("Archive failed");
        expect(toast).toHaveTextContent("403 Forbidden");
    });

    it("does not deliver a non-error assertively", async () => {
        renderWithProvider(<Raiser />);
        await userEvent.click(screen.getByText("raise-success"));

        // The message is shown, but not as role=alert — only failures interrupt the user.
        expect(screen.getByText("Archived")).toBeInTheDocument();
        expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    });

    it("dismisses on the close button", async () => {
        renderWithProvider(<Raiser />);
        await userEvent.click(screen.getByText("raise-error"));
        expect(screen.getByRole("alert")).toBeInTheDocument();

        await userEvent.click(screen.getByRole("button", { name: /dismiss error notification/i }));
        expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    });

    it("gives an error the app's longer 8s window before auto-hiding", () => {
        jest.useFakeTimers();
        renderWithProvider(<Raiser />);
        // userEvent needs real timers, so dispatch directly under fake timers.
        act(() => {
            screen.getByText("raise-error").click();
        });
        // Still present at the 5s mark that dismisses a success.
        act(() => {
            jest.advanceTimersByTime(5_000);
        });
        expect(screen.getByRole("alert")).toBeInTheDocument();
        // Gone once the error window elapses — matching components/search/hooks/useToasts.tsx.
        act(() => {
            jest.advanceTimersByTime(3_500);
        });
        expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    });

    it("auto-dismisses a success after its duration", () => {
        jest.useFakeTimers();
        renderWithProvider(<Raiser />);
        act(() => {
            screen.getByText("raise-success").click();
        });
        expect(screen.getByText("Archived")).toBeInTheDocument();

        act(() => {
            jest.advanceTimersByTime(5_000);
        });
        expect(screen.queryByText("Archived")).not.toBeInTheDocument();
    });

    it("collapses an identical repeat instead of stacking duplicates", async () => {
        renderWithProvider(<Raiser />);
        await userEvent.click(screen.getByText("raise-error"));
        await userEvent.click(screen.getByText("raise-error"));

        expect(screen.getAllByRole("alert")).toHaveLength(1);
    });

    it("caps the stack so a burst cannot fill the viewport", async () => {
        renderWithProvider(<Raiser />);
        // Five distinct toasts; the cap is four, so the oldest is dropped.
        await userEvent.click(screen.getByText("raise-error"));
        await userEvent.click(screen.getByText("raise-success"));
        await userEvent.click(screen.getByText("raise-warning"));
        await userEvent.click(screen.getByText("raise-info"));

        // Four distinct toasts raised; the cap is four so all remain, and a fifth would evict.
        expect(screen.getByText("Archive failed")).toBeInTheDocument();
        expect(screen.getByText("Heads up")).toBeInTheDocument();
    });

    it("dismissAll clears the whole stack", async () => {
        renderWithProvider(<Raiser />);
        await userEvent.click(screen.getByText("raise-error"));
        await userEvent.click(screen.getByText("raise-warning"));
        await userEvent.click(screen.getByText("dismiss-all"));

        expect(screen.queryByRole("alert")).not.toBeInTheDocument();
        expect(screen.queryByText("Saved with warnings")).not.toBeInTheDocument();
    });

    it("delivers an error assertively via Cloudscape's ariaRole", async () => {
        renderWithProvider(<Raiser />);
        await userEvent.click(screen.getByText("raise-error"));
        expect(screen.getByRole("alert")).toHaveTextContent("Archive failed");
    });

    it("renders through Cloudscape Flashbar in the shared top-right position", async () => {
        renderWithProvider(<Raiser />);
        await userEvent.click(screen.getByText("raise-error"));

        const region = screen.getByLabelText("Notifications");
        // Same placement as components/search/SearchNotifications/ToastManager.tsx.
        expect(region).toHaveStyle({ position: "fixed", top: "20px", right: "20px" });
        // Cloudscape groups the stack; presence of the group proves Flashbar rendered it.
        expect(region.querySelector('[role="group"]')).toBeTruthy();
    });

    it("returns the id of the toast on screen for a collapsed repeat (#2030)", async () => {
        const ids: string[] = [];
        const IdRaiser: React.FC = () => {
            const toast = useToast();
            return (
                <>
                    <button
                        onClick={() =>
                            ids.push(
                                toast.error("Archive failed", { description: "403 Forbidden" })
                            )
                        }
                    >
                        raise
                    </button>
                    <button onClick={() => toast.dismiss(ids[ids.length - 1])}>
                        dismiss-latest
                    </button>
                </>
            );
        };
        renderWithProvider(<IdRaiser />);
        await userEvent.click(screen.getByText("raise"));
        await userEvent.click(screen.getByText("raise"));

        expect(screen.getAllByRole("alert")).toHaveLength(1);
        expect(ids[1]).toBe(ids[0]);
        // A caller that dismisses its own toast by the id it was given dismisses the one on screen.
        await userEvent.click(screen.getByText("dismiss-latest"));
        expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    });

    it("starts no dismiss timer for a collapsed repeat (#2030)", () => {
        jest.useFakeTimers();
        const setTimeoutSpy = jest.spyOn(global, "setTimeout");
        renderWithProvider(<Raiser />);
        act(() => {
            screen.getByText("raise-error").click();
        });
        act(() => {
            screen.getByText("raise-error").click();
        });

        // One 8 s error window, for the one toast on screen.
        expect(setTimeoutSpy.mock.calls.filter(([, ms]) => ms === 8000)).toHaveLength(1);
        setTimeoutSpy.mockRestore();
    });

    describe("focus (#1085)", () => {
        // Cloudscape moves focus to a new alert with CSS.escape, which jsdom does not provide.
        beforeAll(() => {
            const g = globalThis as any;
            if (!g.CSS?.escape) {
                g.CSS = {
                    ...(g.CSS ?? {}),
                    escape: (value: string) => value.replace(/["\\]/g, "\\$&"),
                };
            }
        });

        const raise = (label: string) => {
            const button = screen.getByText(label);
            act(() => {
                button.focus();
                button.click();
            });
            return button;
        };

        it("returns focus to the control the user was on when a focused error toast hides itself", () => {
            jest.useFakeTimers();
            renderWithProvider(<Raiser />);
            raise("raise-success");
            const raiseError = raise("raise-error");

            // Cloudscape moves focus to an alert added while another toast is showing.
            act(() => {
                jest.advanceTimersByTime(600);
            });
            expect(screen.getByRole("alert")).toContainElement(
                document.activeElement as HTMLElement
            );

            act(() => {
                jest.advanceTimersByTime(8_000);
            });
            expect(screen.queryByRole("alert")).not.toBeInTheDocument();
            expect(document.activeElement).toBe(raiseError);
        });

        it("returns focus when a caller dismisses the focused toast by id", () => {
            jest.useFakeTimers();
            renderWithProvider(<Raiser />);
            raise("raise-success");
            const raiseError = raise("raise-error");
            act(() => {
                jest.advanceTimersByTime(600);
            });
            expect(screen.getByRole("alert")).toContainElement(
                document.activeElement as HTMLElement
            );

            // dismissAll is a caller's dismissal; focus is not left on the page body.
            act(() => {
                screen.getByText("dismiss-all").click();
            });
            expect(screen.queryByRole("alert")).not.toBeInTheDocument();
            expect(document.activeElement).toBe(raiseError);
        });

        it("leaves the close button's focus move to Cloudscape", () => {
            jest.useFakeTimers();
            renderWithProvider(<Raiser />);
            raise("raise-success");
            raise("raise-error");
            act(() => {
                jest.advanceTimersByTime(600);
            });

            fireEvent.click(screen.getByRole("button", { name: /dismiss error notification/i }));
            act(() => {
                jest.advanceTimersByTime(10);
            });
            // Cloudscape moves focus to the next toast's close button, not back to the page.
            expect(document.activeElement).toBe(
                screen.getByRole("button", { name: /dismiss success notification/i })
            );
        });
    });

    // #1085 with other toasts on screen. Cloudscape animates a removed toast out (its node stays on the
    // page for the exit) unless motion is reduced, so each case runs both ways.
    describe.each([
        ["motion on", false],
        ["reduced motion", true],
    ])("focus with other toasts on screen (%s)", (_mode, reducedMotion) => {
        const ids: Record<string, string> = {};
        let noteCount = 0;
        const StackRaiser: React.FC = () => {
            const toast = useToast();
            return (
                <>
                    <button
                        onClick={() =>
                            (ids.error = toast.error("Archive failed", {
                                description: "403 Forbidden",
                            }))
                        }
                    >
                        raise-error
                    </button>
                    <button onClick={() => (ids.success = toast.success("Archived"))}>
                        raise-success
                    </button>
                    <button onClick={() => toast.warning("Pinned", { duration: 0 })}>
                        raise-pinned
                    </button>
                    <button onClick={() => toast.info("Heads up")}>raise-info</button>
                    <button onClick={() => toast.info(`Note ${++noteCount}`)}>raise-note</button>
                    <button onClick={() => toast.dismiss(ids.error)}>dismiss-error-by-id</button>
                    <button onClick={() => toast.dismissAll()}>dismiss-all</button>
                    <button>elsewhere</button>
                </>
            );
        };

        beforeAll(() => {
            const g = globalThis as any;
            if (!g.CSS?.escape) {
                g.CSS = {
                    ...(g.CSS ?? {}),
                    escape: (value: string) => value.replace(/["\\]/g, "\\$&"),
                };
            }
        });
        beforeEach(() => {
            jest.useFakeTimers();
            noteCount = 0;
            if (reducedMotion) document.body.classList.add("awsui-motion-disabled");
            renderWithProvider(<StackRaiser />);
        });
        afterEach(() => {
            document.body.classList.remove("awsui-motion-disabled");
        });

        // A toast's text inside the stack (a status toast's text is also in Cloudscape's announcer).
        const inStack = (text: string) =>
            within(screen.getByLabelText("Notifications")).getByText(text);
        const tick = (ms: number) =>
            act(() => {
                jest.advanceTimersByTime(ms);
            });
        // A click from the keyboard user's point of view: the control has focus as it is pressed.
        const press = (label: string) => {
            const button = screen.getByText(label);
            act(() => {
                button.focus();
                button.click();
            });
            return button;
        };
        // A toast raised by the page, with focus left where it is.
        const raiseInBackground = (label: string) =>
            act(() => {
                screen.getByText(label).click();
            });
        // Raise the error while another toast shows, and let Cloudscape move focus into it.
        const errorTakesFocus = () => {
            const control = press("raise-error");
            tick(600);
            expect(screen.getByRole("alert")).toContainElement(
                document.activeElement as HTMLElement
            );
            return control;
        };

        it("returns focus when the focused error's timer ends while a pinned toast stays", () => {
            press("raise-pinned");
            const control = errorTakesFocus();

            tick(8_000);
            tick(500);
            expect(screen.queryByRole("alert")).not.toBeInTheDocument();
            expect(inStack("Pinned")).toBeInTheDocument();
            expect(document.activeElement).toBe(control);

            // Nothing moves focus later, when the stack next renders.
            raiseInBackground("raise-info");
            tick(10);
            expect(document.activeElement).toBe(control);
        });

        it("returns focus when the focused error's timer ends while a later toast stays", () => {
            press("raise-success");
            const control = errorTakesFocus();
            tick(3_400);
            raiseInBackground("raise-info"); // on screen until 9 s; the error leaves at 8 s

            tick(4_000);
            tick(500);
            expect(screen.queryByRole("alert")).not.toBeInTheDocument();
            expect(inStack("Heads up")).toBeInTheDocument();
            expect(document.activeElement).toBe(control);
        });

        it("returns focus when the page dismisses the focused error by id while a toast stays", () => {
            press("raise-pinned");
            const control = errorTakesFocus();

            raiseInBackground("dismiss-error-by-id");
            tick(500);
            expect(screen.queryByRole("alert")).not.toBeInTheDocument();
            expect(inStack("Pinned")).toBeInTheDocument();
            expect(document.activeElement).toBe(control);
        });

        it("after the close button moves focus to the next toast, returns focus when that one leaves", () => {
            press("raise-success");
            const control = errorTakesFocus();

            fireEvent.click(screen.getByRole("button", { name: /dismiss error notification/i }));
            tick(200);
            expect(document.activeElement).toBe(
                screen.getByRole("button", { name: /dismiss success notification/i })
            );

            tick(5_000); // the success toast's 5 s window ends; the stack is empty
            expect(screen.queryByText("Archived")).not.toBeInTheDocument();
            expect(document.activeElement).toBe(control);
        });

        it("returns focus when the cap drops the focused error", () => {
            press("raise-pinned");
            const control = errorTakesFocus();
            // Four more toasts: the cap of four drops the pinned toast, then the error.
            for (let i = 0; i < 4; i++) raiseInBackground("raise-note");
            tick(500);

            expect(screen.queryByRole("alert")).not.toBeInTheDocument();
            expect(inStack("Note 4")).toBeInTheDocument();
            expect(document.activeElement).toBe(control);
        });

        it("returns focus when dismissAll clears three toasts", () => {
            press("raise-success");
            const control = errorTakesFocus();
            raiseInBackground("raise-info");

            raiseInBackground("dismiss-all");
            tick(500);
            expect(screen.queryByLabelText("Notifications")).not.toBeInTheDocument();
            expect(document.activeElement).toBe(control);
        });

        it("leaves focus where the user moved it", () => {
            press("raise-pinned");
            errorTakesFocus();
            const elsewhere = screen.getByText("elsewhere");
            act(() => elsewhere.focus());

            tick(8_000);
            tick(500);
            expect(screen.queryByRole("alert")).not.toBeInTheDocument();
            expect(document.activeElement).toBe(elsewhere);
        });
    });

    it("degrades to a no-op outside a provider rather than throwing", async () => {
        // A component rendered in isolation (or a unit test without the provider) must still work.
        const logSpy = jest.spyOn(console, "log").mockImplementation(() => undefined);
        expect(() => render(<Raiser />)).not.toThrow();
        await userEvent.click(screen.getByText("raise-error"));
        expect(logSpy).toHaveBeenCalledWith(expect.stringContaining("Archive failed"));
        logSpy.mockRestore();
    });
});

describe("toastErrorMessage", () => {
    it("uses an Error's message", () => {
        expect(toastErrorMessage(new Error("Pipeline is archived"))).toBe("Pipeline is archived");
    });

    it("passes a raw string through", () => {
        expect(toastErrorMessage("plain failure")).toBe("plain failure");
    });

    it("reads message/error/detail off a plain object", () => {
        expect(toastErrorMessage({ message: "from message" })).toBe("from message");
        expect(toastErrorMessage({ error: "from error" })).toBe("from error");
        expect(toastErrorMessage({ detail: "from detail" })).toBe("from detail");
    });

    it("falls back rather than rendering [object Object]", () => {
        expect(toastErrorMessage({ unexpected: true })).toBe("The request was rejected.");
        expect(toastErrorMessage(undefined)).toBe("The request was rejected.");
        expect(toastErrorMessage(null, "custom")).toBe("custom");
    });

    it("falls back for an Error with an empty message", () => {
        expect(toastErrorMessage(new Error(""))).toBe("The request was rejected.");
    });
});
