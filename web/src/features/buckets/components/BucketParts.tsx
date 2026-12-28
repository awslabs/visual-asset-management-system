/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Small building blocks the Bucket Management surfaces share: the tone pill, a form field, the
 * action button that is busy or greyed with a reason, the code block with its copy button, and a
 * bucket location that breaks only after a `/` (in the list, its cards and the dialog titles). They
 * compose the orchestration kit (`BusyButton`, `DisabledReasonButton`) rather than replace it.
 */

import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import { BusyButton } from "../../orchestration/components/BusyControls";
import { DisabledReasonButton } from "../../orchestration/components/DisabledReason";
import { BucketTone, COPIED_NOTICE_MS, POLICY_TEXT } from "../constants";
import { stepSegments } from "../bucketRegistrations";
import {
    btnSmall,
    codeBlock,
    fieldDescription,
    fieldError,
    fieldLabel,
    fieldLabelInline,
    TONE_CLASSES,
    TONE_ICONS,
    TONE_MARKS,
    tonePill,
} from "./bucketStyles";

const slashSegments = (text: string): string[] => {
    const parts = text.split("/");
    const segments = parts.map((part, index) => (index < parts.length - 1 ? `${part}/` : part));
    return segments.filter((segment, index) => segment !== "" || index === 0);
};

/** The nearest ancestor laid out as a block (the line box a value wraps in). */
const blockOf = (element: HTMLElement): HTMLElement => {
    let block: HTMLElement | null = element;
    while (block && getComputedStyle(block).display.startsWith("inline"))
        block = block.parentElement;
    return block ?? element;
};

let measureContext: OffscreenCanvasRenderingContext2D | null | undefined;
/**
 * The width of `text` on one line in the font of `element` (an offscreen canvas, no layout); null where
 * the browser cannot tell, and every segment then keeps to its inline block.
 */
const textWidth = (text: string, element: HTMLElement): number | null => {
    if (measureContext === undefined) {
        try {
            measureContext =
                typeof OffscreenCanvas === "undefined"
                    ? null
                    : new OffscreenCanvas(1, 1).getContext("2d");
        } catch {
            measureContext = null;
        }
    }
    if (!measureContext) return null;
    measureContext.font = getComputedStyle(element).font;
    return measureContext.measureText(text).width;
};

/**
 * `text` that may break after each `/` (a `<wbr>`) and inside a `/`-segment only when the segment is
 * longer than the line. A segment that fits a line is an inline block no wider than the line, so when
 * it does not fit the rest of a line it moves to the next one whole: a folder name or a placeholder such
 * as `{assetId}` never breaks at a hyphen. A segment longer than the line (measured in its font against
 * the width of the block it wraps in, again when that width changes) flows as text from where the line
 * stands and breaks at a hyphen, else anywhere, so no short line is left before or after it.
 *
 * Assistive technology reads every break point (a `<wbr>`, an inline block) as a space ("scans/ lidar/"),
 * so the broken text is hidden from it (`aria-hidden`) and the text as written follows in the site's
 * visually hidden `sr-only` span. That span is not selectable (`select-none`), so a copy of the value
 * holds it once, as shown.
 */
export const SlashBreaks: React.FC<{ text: string }> = ({ text }) => {
    const ref = useRef<HTMLSpanElement>(null);
    const segments = slashSegments(text);
    const [long, setLong] = useState<boolean[]>([]);
    useLayoutEffect(() => {
        const holder = ref.current;
        if (!holder) return;
        const block = blockOf(holder);
        const measure = () => {
            const style = getComputedStyle(block);
            const line =
                block.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
            const next = segments.map((segment) => {
                const width = textWidth(segment, holder);
                return width !== null && line > 0 && width > line + 0.5;
            });
            setLong((previous) =>
                previous.length === next.length && previous.every((v, i) => v === next[i])
                    ? previous
                    : next
            );
        };
        measure();
        if (typeof ResizeObserver === "undefined") return;
        const observer = new ResizeObserver(measure);
        observer.observe(block);
        return () => observer.disconnect();
        // The segments follow `text`.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [text]);
    return (
        <span ref={ref}>
            <span aria-hidden="true" data-testid="bucket-path-shown">
                {segments.map((segment, index) => (
                    <React.Fragment key={index}>
                        {index > 0 && <wbr />}
                        <span
                            className={long[index] ? "inline" : "inline-block max-w-full"}
                            data-testid="bucket-path-segment"
                        >
                            {segment}
                        </span>
                    </React.Fragment>
                ))}
            </span>
            <span className="sr-only select-none" data-testid="bucket-path-spoken">
                {text}
            </span>
        </span>
    );
};

/**
 * `text` with the bucket location it names broken as `SlashBreaks` breaks it, and its other words
 * wrapping as text: the duplicate note ("Second record of ...") and a dialog title ("Validate ...").
 * The location is found from the end, where every such text puts it.
 */
export const TextWithLocation: React.FC<{ text: string; location: string }> = ({
    text,
    location,
}) => {
    const at = location ? text.lastIndexOf(location) : -1;
    if (at < 0) return <SlashBreaks text={text} />;
    return (
        <>
            {text.slice(0, at)}
            <SlashBreaks text={location} />
            {text.slice(at + location.length)}
        </>
    );
};

/** A status or result pill: the StatusBadge look, by tone. */
export const TonePill: React.FC<{ tone: BucketTone; label: string; testId?: string }> = ({
    tone,
    label,
    testId,
}) => (
    <span className={`${tonePill} ${TONE_CLASSES[tone]}`} data-testid={testId}>
        {TONE_MARKS[tone] === "spinner" ? (
            <span
                aria-hidden="true"
                className="orch-outline inline-block h-3 w-3 rounded-full border-2 border-current border-r-transparent animate-spin"
            />
        ) : TONE_MARKS[tone] === "dot" ? (
            <span aria-hidden="true" className="inline-block h-2 w-2 rounded-full bg-current" />
        ) : (
            TONE_ICONS[tone] && <span aria-hidden="true">{TONE_ICONS[tone]}</span>
        )}
        <span>{label}</span>
    </span>
);

/** The ids a field's control points at with `aria-describedby`. */
export const describedBy = (
    id: string,
    { description, error }: { description?: React.ReactNode; error?: string }
): string | undefined =>
    [description ? `${id}-description` : null, error ? `${id}-error` : null]
        .filter(Boolean)
        .join(" ") || undefined;

/**
 * A labelled form field: the label above the control, then the description or constraint and the
 * inline error. The control is the child; give it `id`, and `aria-describedby` from `describedBy`.
 */
export const Field: React.FC<{
    id: string;
    label: React.ReactNode;
    description?: React.ReactNode;
    error?: string;
    /**
     * An information control shown after the label, outside it: a press on it inside the label would
     * move focus to the field.
     */
    info?: React.ReactNode;
    children: React.ReactNode;
}> = ({ id, label, description, error, info, children }) => (
    <div>
        {info ? (
            <div className="mb-1 flex items-center gap-1.5">
                <label htmlFor={id} className={fieldLabelInline}>
                    {label}
                </label>
                {info}
            </div>
        ) : (
            <label htmlFor={id} className={fieldLabel}>
                {label}
            </label>
        )}
        {children}
        {description && (
            <p id={`${id}-description`} className={fieldDescription}>
                {description}
            </p>
        )}
        {error && (
            <p id={`${id}-error`} className={fieldError}>
                {error}
            </p>
        )}
    </div>
);

/**
 * A dialog or step action: greyed with its reason (`DisabledReasonButton`: focusable, the reason on
 * hover and focus, a press does nothing) when one is given, else busy while its request is in flight
 * (`BusyButton`).
 */
export const ActionButton = React.forwardRef<
    HTMLButtonElement,
    {
        onClick: () => void;
        busy?: boolean;
        busyLabel?: string;
        disabledReason?: string;
        className: string;
        testId?: string;
        children: React.ReactNode;
    }
>(({ onClick, busy = false, busyLabel, disabledReason, className, testId, children }, ref) =>
    disabledReason ? (
        <DisabledReasonButton
            disabledReason={disabledReason}
            className={className}
            data-testid={testId}
        >
            {children}
        </DisabledReasonButton>
    ) : (
        <BusyButton
            ref={ref}
            busy={busy}
            busyLabel={busyLabel}
            onClick={onClick}
            className={className}
            data-testid={testId}
        >
            {children}
        </BusyButton>
    )
);
ActionButton.displayName = "ActionButton";

/**
 * Copies `text` to the clipboard and says whether it worked, in a polite live region beside the
 * button (no toast: copying changes nothing). Without the Clipboard API it says to select the text.
 */
export const CopyButton: React.FC<{ text: string; label: string }> = ({ text, label }) => {
    const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
    const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
    useEffect(
        () => () => {
            if (timer.current) clearTimeout(timer.current);
        },
        []
    );
    const copy = async () => {
        if (timer.current) clearTimeout(timer.current);
        try {
            if (!navigator.clipboard?.writeText) throw new Error("no clipboard");
            await navigator.clipboard.writeText(text);
            setState("copied");
            timer.current = setTimeout(() => setState("idle"), COPIED_NOTICE_MS);
        } catch {
            setState("failed");
        }
    };
    return (
        <div className="flex flex-wrap items-center gap-2">
            <button type="button" onClick={() => void copy()} className={btnSmall}>
                {label}
            </button>
            <span aria-live="polite" className="text-xs text-text-secondary">
                {state === "copied"
                    ? POLICY_TEXT.copied
                    : state === "failed"
                    ? POLICY_TEXT.copyFailed
                    : ""}
            </span>
        </div>
    );
};

/**
 * Generated policy text with its copy button. The block scrolls on its own (bounded height) and is a
 * labelled, focusable region, so a keyboard user can scroll it.
 */
export const CodeBlock: React.FC<{
    text: string;
    copyLabel: string;
    regionLabel: string;
    testId: string;
}> = ({ text, copyLabel, regionLabel, testId }) => (
    <div className="space-y-2">
        <div role="region" aria-label={regionLabel} tabIndex={0} className="rounded-md">
            <pre data-testid={testId} className={codeBlock}>
                {text}
            </pre>
        </div>
        <CopyButton text={text} label={copyLabel} />
    </div>
);

/** The API's steps, numbered, as it words them. */
export const StepList: React.FC<{ steps?: string[]; testId: string }> = ({ steps, testId }) =>
    steps && steps.length > 0 ? (
        <ol
            data-testid={testId}
            className="list-decimal space-y-1 pl-5 text-sm text-text-primary [overflow-wrap:anywhere]"
        >
            {steps.map((step) => (
                <li key={step}>
                    {/* A command in the step (the API words the step around it) is set in the site's
                        code element, as the help texts set commands and values (`<code>`). */}
                    {stepSegments(step).map((segment, index) =>
                        segment.command ? (
                            <code key={index} data-testid="step-command">
                                {segment.text}
                            </code>
                        ) : (
                            <React.Fragment key={index}>{segment.text}</React.Fragment>
                        )
                    )}
                </li>
            ))}
        </ol>
    ) : null;

/** One label and value of a summary list. */
export const SummaryItem: React.FC<{ label: string; children: React.ReactNode }> = ({
    label,
    children,
}) => (
    <div className="min-w-0">
        <dt className="text-xs font-medium uppercase tracking-wide text-text-secondary">{label}</dt>
        <dd className="m-0 mt-0.5 text-sm text-text-primary [overflow-wrap:anywhere]">
            {children}
        </dd>
    </div>
);
