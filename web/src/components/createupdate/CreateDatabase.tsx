/*
 * Copyright 2022 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    Modal,
    Box,
    SpaceBetween,
    Button,
    Form,
    FormField,
    Input,
    Textarea,
    MultiselectProps,
    Select,
    SelectProps,
    Checkbox,
} from "@cloudscape-design/components";
import Multiselect from "@cloudscape-design/components/multiselect";
import { useState, useEffect, useRef } from "react";
import { useRuntimeConfig } from "../../context/RuntimeConfigContext";
import {
    readAssetCapabilities,
    sameCapabilityIds,
    sortedCapabilityIds,
} from "../../common/assetCapabilities";
import { createDatabase, updateDatabase, fetchBuckets } from "../../services/APIService";
import {
    fetchComplianceSchemas,
    bindableSchemas,
    bindSchemaToDatabase,
    unbindSchemaFromDatabase,
    getDatabaseBindings,
} from "../../services/ComplianceService";
import { useAllowedRoutes } from "../../features/orchestration/permissions/useAllowedRoutes";
import { compareLocations } from "../../features/buckets/bucketRegistrations";
import Synonyms from "../../synonyms";
import {
    REMOVE_BINDING_CONFIRM_LABEL,
    REMOVE_BINDING_HEADER,
    removeBindingConfirmation,
} from "../compliance/bindingConfirmations";
import { loadFailureMessage } from "../compliance/listingStates";

// Compliance routes behind the schema-binding field; the field is shown only when the caller
// may list schemas and bind one to the database.
const COMPLIANCE_SCHEMAS_API_ROUTE = "/compliance/schemas";
const COMPLIANCE_BIND_DATABASE_API_ROUTE = "/compliance/bind/{databaseId}";
// The bucket listing behind the default-bucket selector. It is an administrator route, so it is
// read only once the modal opens and only when the caller may call it: the Databases page keeps
// this component mounted (as the create modal and as the edit modal of a selected row) for
// callers who may only list databases.
const BUCKETS_API_ROUTE = "/buckets";
const NO_BUCKET_AVAILABLE_MESSAGE =
    "No bucket is available to your role. Ask an administrator for a bucket permission.";

interface CreateDatabaseProps {
    open: boolean;
    setOpen: (open: boolean) => void;
    setReload: (reload: boolean) => void;
    initState?: DatabaseRecord;
}

interface DatabaseFields {
    databaseId: string;
    description: string;
    defaultBucketId?: string;
    restrictMetadataOutsideSchemas?: boolean;
    restrictFileUploadsToExtensions?: string;
    // `undefined` = not chosen. A create then omits the list and the server applies its defaults.
    allowedAssetCapabilities?: string[];
    defaultAssetCapabilities?: string[];
}

// The database as GET /database returns it: the saved fields plus the name and prefix of its bucket,
// which the edit form shows for a bucket the role's bucket list does not include.
interface DatabaseRecord extends DatabaseFields {
    bucketName?: string;
    baseAssetsPrefix?: string;
}

interface BucketOption {
    bucketId: string;
    bucketName: string;
    baseAssetsPrefix: string;
    // The VAMS default asset bucket, which houses pipeline template data and execution-time run I/O.
    isDefault?: boolean;
    // The bucket's Region; absent on a bucket in the deployment Region registered without one.
    bucketRegion?: string | null;
    bucketAccountId?: string | null;
    // Whether S3 Transfer Acceleration is on for the bucket, as the API reports it.
    isAccelerated?: boolean;
    // "runtime" for a bucket added at run time (Bucket Management), else the deployment configuration.
    source?: string;
    // The folder layout of new assets under the prefix: "{assetId}" or "{databaseId}/{assetId}".
    assetLayout?: string;
}

// "name - prefix (region) (VAMS default) (accelerated)", with the optional parts present when known,
// and "(added at run time, layout <layout>)" for a bucket the API reports as added at run time. The
// list is GET /buckets as the API answers it (active buckets the role may read); nothing is filtered here.
export function bucketOptionLabel(bucket: BucketOption): string {
    const runtime =
        bucket.source === "runtime"
            ? ` (added at run time${bucket.assetLayout ? `, layout ${bucket.assetLayout}` : ""})`
            : "";
    return `${bucket.bucketName}${bucket.baseAssetsPrefix ? ` - ${bucket.baseAssetsPrefix}` : ""}${
        bucket.bucketRegion ? ` (${bucket.bucketRegion})` : ""
    }${bucket.isDefault ? " (VAMS default)" : ""}${
        bucket.isAccelerated ? " (accelerated)" : ""
    }${runtime}`;
}

// The picker's order: the VAMS default bucket first, then by bucket name and prefix (the bucket root
// first), as the Bucket Management page orders its list. A copy; the API's answer is not changed.
export function sortBucketOptions<T extends BucketOption>(buckets: readonly T[]): T[] {
    return [...buckets].sort(
        (a, b) => Number(!!b.isDefault) - Number(!!a.isDefault) || compareLocations(a, b)
    );
}

// null when the name holds only letters, digits, - and _; otherwise the character-set message
function validateDatabaseNameLowercase(name: string) {
    return name.match(/^[-_a-zA-Z0-9]*$/) !== null
        ? null
        : "No special characters or spaces except - and _";
}

// null when the name is 4-63 characters long; otherwise the length message
function validateDatabaseNameLength(name: string) {
    return name.length >= 4 && name.length <= 63 ? null : "Between 4 and 63 characters";
}

// databaseId cannot be named "GLOBAL" (case insenstive)
function validateDatabaseNameGlobal(name: string) {
    return name.toLowerCase() !== "global"
        ? null
        : `${Synonyms.Database} Id cannot be named GLOBAL`;
}

// chain together the above three functions, when they return null, then return null
function validateDatabaseName(name: string) {
    return (
        validateDatabaseNameLowercase(name) ||
        validateDatabaseNameLength(name) ||
        validateDatabaseNameGlobal(name)
    );
}

// when a string is between the given min and max characters, return null, otherwise return an error message including the range
function validateDatabaseDescriptionLength(description: string) {
    const min = 4,
        max = 256;
    // The API removes surrounding whitespace before applying its own length constraint, so
    // the trimmed length is what decides whether a value is accepted.
    const trimmed = description.trim();
    return trimmed.length >= min && trimmed.length <= max
        ? null
        : `Between ${min} and ${max} characters`;
}

// Validate file extensions format (the same rule as the API's database model)
export function validateFileExtensions(extensions: string): string | null {
    if (!extensions || extensions.trim() === "") {
        return null; // Empty is valid (means no restrictions)
    }

    // Check for .all special case
    if (extensions.trim().toLowerCase() === ".all") {
        return null;
    }

    // Split by comma and validate each extension
    const extList = extensions.split(",").map((ext) => ext.trim());

    for (const ext of extList) {
        // Must start with a dot
        if (!ext.startsWith(".")) {
            return "Each extension must start with a dot (e.g., .jpg)";
        }
        // Must have at least one character after the dot
        if (ext.length < 2) {
            return "Extensions must have at least one character after the dot";
        }
        // Letters, digits, "_" (.x_t) and "." (a multi-part extension such as .tar.gz)
        if (!/^\.[\p{L}\p{N}_.]+$/u.test(ext)) {
            return "Extensions can only contain letters, numbers, underscores and dots after the leading dot";
        }
    }

    return null;
}

// The fields a database save sends, with an absent value written as its default, so a form and
// the database it was loaded from compare equal when nothing was edited.
function databaseFields(state: DatabaseFields) {
    return {
        databaseId: state.databaseId || "",
        description: state.description || "",
        defaultBucketId: state.defaultBucketId || "",
        restrictMetadataOutsideSchemas: state.restrictMetadataOutsideSchemas || false,
        restrictFileUploadsToExtensions: state.restrictFileUploadsToExtensions || "",
        allowedAssetCapabilities: sortedCapabilityIds(state.allowedAssetCapabilities),
        defaultAssetCapabilities: sortedCapabilityIds(state.defaultAssetCapabilities),
    };
}

// The body of a save. A capability list goes out only when the admin changed it: on create, when
// they chose one (the server applies its defaults to an omitted list); on edit, when it differs
// from the saved record.
function saveFields(state: DatabaseFields, saved: DatabaseFields | null) {
    const { allowedAssetCapabilities, defaultAssetCapabilities, ...fields } = databaseFields(state);
    const lists: { allowedAssetCapabilities?: string[]; defaultAssetCapabilities?: string[] } = {};
    const send = (
        key: "allowedAssetCapabilities" | "defaultAssetCapabilities",
        value: string[]
    ) => {
        const chosen = state[key] !== undefined;
        if (saved === null ? chosen : !sameCapabilityIds(value, saved[key])) lists[key] = value;
    };
    send("allowedAssetCapabilities", allowedAssetCapabilities);
    send("defaultAssetCapabilities", defaultAssetCapabilities);
    return { ...fields, ...lists };
}

function sameDatabaseFields(a: DatabaseFields, b: DatabaseFields): boolean {
    return JSON.stringify(databaseFields(a)) === JSON.stringify(databaseFields(b));
}

export default function CreateDatabase({
    open,
    setOpen,
    setReload,
    initState,
}: CreateDatabaseProps) {
    // const initFormState: DatabaseFields = {
    //     databaseId: "",
    //     description: "",
    // };
    // if (initState) {
    //     Object.assign(initFormState, initState);
    // }
    const [formState, setFormState] = useState<DatabaseFields>({
        databaseId: "",
        description: "",
        ...initState,
    });
    // The database as last saved: the record being edited, or null until a create succeeds. A
    // save is sent only when the form differs from it.
    const [savedState, setSavedState] = useState<DatabaseFields | null>(
        initState?.databaseId ? { ...initState } : null
    );

    const createOrUpdate = (initState && initState.databaseId && "Update") || "Create";

    const [selectedOptions, setSelectedOptions] = useState<MultiselectProps.Option[]>([]);
    const [buckets, setBuckets] = useState<BucketOption[]>([]);
    const [selectedBucket, setSelectedBucket] = useState<SelectProps.Option | null>(null);
    const [loadingBuckets, setLoadingBuckets] = useState(false);
    // Whether GET /buckets answered with a list. The API lists only the buckets the role may read, so
    // an empty answer means no bucket is available to the role.
    const [bucketsLoaded, setBucketsLoaded] = useState(false);
    // Whether the bucket list request ended, with or without a list.
    const [bucketsSettled, setBucketsSettled] = useState(false);

    const [groupOptions, setGroupOptions] = useState<MultiselectProps.Option[]>([]);
    const [loadingGroups, setLoadingGroups] = useState(true);
    const [inProgress, setInProgress] = useState(false);
    const [formError, setFormError] = useState("");
    // Validation messages wait for the first edit, as in UpdateAsset. The dialog opens with an
    // empty name and description, and each fails its check; the Create button is disabled for the
    // invalid form whether or not the messages are shown. One bucket message is different: with no
    // bucket for the role, the field says so at once, because that explains an empty list rather
    // than something the user typed.
    const [isFormTouched, setIsFormTouched] = useState(false);

    // A failed permissions check is retried once each time the form opens (by the bucket list
    // below); the schema-binding field follows the retried answer.
    const {
        loading: permissionsLoading,
        failed: permissionsFailed,
        retry: retryPermissions,
        can: canCallRoute,
    } = useAllowedRoutes({ databaseId: initState?.databaseId });
    // Compliance schema binding. Editing a database reads its current binding first, so the field
    // also needs the binding's GET there; a new database has no binding to read.
    const canBindComplianceSchema =
        canCallRoute("GET", COMPLIANCE_SCHEMAS_API_ROUTE) &&
        canCallRoute("PUT", COMPLIANCE_BIND_DATABASE_API_ROUTE) &&
        (!initState?.databaseId || canCallRoute("GET", COMPLIANCE_BIND_DATABASE_API_ROUTE));
    // None removes a bound schema through the binding's DELETE; while none is bound it removes
    // nothing, so it stays offered then.
    const canUnbindComplianceSchema = canCallRoute("DELETE", COMPLIANCE_BIND_DATABASE_API_ROUTE);
    const canListBuckets = canCallRoute("GET", BUCKETS_API_ROUTE);
    const [schemaOptions, setSchemaOptions] = useState<SelectProps.Option[]>([]);
    const [selectedSchema, setSelectedSchema] = useState<SelectProps.Option | null>(null);
    const [loadingSchemas, setLoadingSchemas] = useState(false);

    const [initialSchemaValue, setInitialSchemaValue] = useState<string | null>(null);
    // Whether the schema list and the database's binding were read. The field is offered only once
    // the binding is known (a new database has none), so a choice is never compared against a
    // binding the form could not read. A failure shows its reason and a Retry, which reads both again.
    const [schemasError, setSchemasError] = useState<string | null>(null);
    const [bindingStatus, setBindingStatus] = useState<"loading" | "loaded" | "failed">("loading");
    const [bindingError, setBindingError] = useState<string | null>(null);
    const [complianceReadAttempt, setComplianceReadAttempt] = useState(0);
    // The confirmation shown before a bound schema is removed (None chosen).
    const [confirmUnbind, setConfirmUnbind] = useState(false);

    // The capability lists: the registry the API returned in /secure-config. An entry the API marks
    // unavailable is not offered; an id the database already holds stays listed and removable.
    const capabilityRegistry = readAssetCapabilities(useRuntimeConfig());
    const capabilityOptions = (ids: string[], offerAvailable: boolean) => {
        const entries = new Map(capabilityRegistry.map((entry) => [entry.id, entry]));
        const offered = capabilityRegistry
            .filter((entry) => entry.available && (offerAvailable || ids.includes(entry.id)))
            .map((entry) => ({
                label: entry.label,
                value: entry.id,
                description: entry.description,
            }));
        const kept = ids
            .filter((id) => !entries.get(id)?.available)
            .map((id) => ({
                label: entries.get(id)?.label || id,
                value: id,
                description: "Not available in this deployment",
            }));
        return [...offered, ...kept];
    };
    const allowedIds = formState.allowedAssetCapabilities || [];
    const defaultIds = formState.defaultAssetCapabilities || [];
    const showCapabilities =
        capabilityRegistry.some((entry) => entry.available) ||
        allowedIds.length > 0 ||
        defaultIds.length > 0;

    // Everything the form reads is loaded when the modal opens, not on mount: the component is
    // mounted while closed.
    useEffect(() => {
        if (!open || !canBindComplianceSchema) return;
        let cancelled = false;
        const loadSchemas = async () => {
            setLoadingSchemas(true);
            setSchemasError(null);
            // Only GLOBAL schemas and this database's own can be bound to it; a new database
            // has none of its own yet.
            const [success, result] = await fetchComplianceSchemas(
                initState?.databaseId || "GLOBAL"
            );
            if (cancelled) return;
            if (success && Array.isArray(result)) {
                setSchemaOptions(
                    bindableSchemas(result).map((s) => ({
                        label: s.schemaName,
                        value: s.schemaName,
                        description: s.description,
                    }))
                );
            } else {
                setSchemaOptions([]);
                setSchemasError(loadFailureMessage("the compliance schemas", result));
            }
            setLoadingSchemas(false);
        };
        loadSchemas();
        return () => {
            cancelled = true;
        };
    }, [open, canBindComplianceSchema, initState?.databaseId, complianceReadAttempt]);

    // Load current schema binding when editing; a new database has none.
    useEffect(() => {
        if (!open || !canBindComplianceSchema) return;
        if (!initState?.databaseId) {
            setBindingStatus("loaded");
            return;
        }
        let cancelled = false;
        const loadBinding = async () => {
            setBindingStatus("loading");
            setBindingError(null);
            const [success, result] = await getDatabaseBindings(initState.databaseId);
            if (cancelled) return;
            if (success && typeof result !== "string") {
                const bound = result.databaseSchema || null;
                setSelectedSchema(bound ? { label: bound, value: bound } : null);
                setInitialSchemaValue(bound);
                setBindingStatus("loaded");
            } else {
                setBindingStatus("failed");
                setBindingError(loadFailureMessage("the compliance schema binding", result));
            }
        };
        loadBinding();
        return () => {
            cancelled = true;
        };
    }, [open, canBindComplianceSchema, initState?.databaseId, complianceReadAttempt]);

    // The list page mounts this form with the list, so the bucket list is read only once the form
    // opens, and only for a role allowed GET /buckets; any other role would get a 403 on every load.
    const [bucketsRequested, setBucketsRequested] = useState(false);
    const permissionsRetried = useRef(false);

    useEffect(() => {
        if (!open) permissionsRetried.current = false;
    }, [open]);

    useEffect(() => {
        if (!open || bucketsRequested || permissionsLoading) return;
        if (!canListBuckets) {
            if (permissionsFailed && !permissionsRetried.current && retryPermissions) {
                permissionsRetried.current = true;
                retryPermissions();
                return;
            }
            setLoadingBuckets(false);
            return;
        }
        setBucketsRequested(true);
        const loadBuckets = async () => {
            setLoadingBuckets(true);
            try {
                const bucketsData = await fetchBuckets();
                if (bucketsData && bucketsData.Items) {
                    // API returns an object with Items array
                    const items: BucketOption[] = sortBucketOptions(bucketsData.Items);
                    setBuckets(items);
                    setBucketsLoaded(true);

                    // Show the bucket the database already uses as selected.
                    const current = items.find(
                        (bucket) => bucket.bucketId === formState.defaultBucketId
                    );
                    if (current) {
                        setSelectedBucket({
                            label: bucketOptionLabel(current),
                            value: current.bucketId,
                        });
                    } else if (items.length === 1 && !formState.defaultBucketId) {
                        // If there's only one bucket and none is set yet, select it by default
                        const bucket = items[0];
                        const option = {
                            label: bucketOptionLabel(bucket),
                            value: bucket.bucketId,
                        };
                        setSelectedBucket(option);
                        setFormState((prevState) => ({
                            ...prevState,
                            defaultBucketId: bucket.bucketId,
                        }));
                    }
                } else {
                    console.error("Failed to fetch buckets or no buckets found:", bucketsData);
                }
            } catch (error) {
                console.error("Error fetching buckets:", error);
            } finally {
                setLoadingBuckets(false);
                setBucketsSettled(true);
            }
        };

        loadBuckets();
    }, [
        open,
        bucketsRequested,
        permissionsLoading,
        canListBuckets,
        permissionsFailed,
        formState.defaultBucketId,
    ]);

    // The bucket list as the API answered it. With none, the role has no bucket to choose; a database
    // whose bucket is not in the list keeps it, and the form shows the bucket name and prefix the
    // database record carries instead of a placeholder.
    const noBucketAvailable = bucketsLoaded && !loadingBuckets && buckets.length === 0;
    const bucketListSettled =
        bucketsSettled || (!permissionsLoading && !canListBuckets && !permissionsFailed);
    const currentBucketNotListed =
        !!initState?.databaseId &&
        bucketListSettled &&
        !!savedState?.defaultBucketId &&
        formState.defaultBucketId === savedState.defaultBucketId &&
        !loadingBuckets &&
        !buckets.some((bucket) => bucket.bucketId === formState.defaultBucketId);
    // The kept bucket as GET /database named it; never the internal bucket id.
    const currentBucketLabel =
        initState?.bucketName && initState.defaultBucketId === formState.defaultBucketId
            ? `${initState.bucketName}${
                  initState.baseAssetsPrefix ? ` - ${initState.baseAssetsPrefix}` : ""
              }`
            : `the bucket this ${Synonyms.database} uses now`;

    // An empty create form for the next database; it keeps the selected bucket so the selector and
    // the form agree.
    const resetCreateForm = () => {
        setFormState((prev) => ({
            databaseId: "",
            description: "",
            defaultBucketId: prev.defaultBucketId,
        }));
        setSavedState(null);
        setSelectedSchema(null);
        setInitialSchemaValue(null);
        setIsFormTouched(false);
    };

    // Cancel or dismiss: the unsaved edits are dropped, so an edit form reopens on the database as
    // last saved and a create form reopens empty.
    const closeModal = () => {
        setOpen(false);
        setFormError("");
        setIsFormTouched(false);
        if (!initState?.databaseId) {
            resetCreateForm();
            return;
        }
        if (savedState) {
            setFormState(savedState);
            const bucket = buckets.find((b) => b.bucketId === savedState.defaultBucketId);
            setSelectedBucket(
                bucket ? { label: bucketOptionLabel(bucket), value: bucket.bucketId } : null
            );
        }
        setSelectedSchema(
            initialSchemaValue ? { label: initialSchemaValue, value: initialSchemaValue } : null
        );
    };

    // Sends the database save only when a database field changed and the schema binding only when
    // the schema selection changed, in that order. A refused save sends no binding; any refusal
    // keeps the modal open with the message, and the modal closes only when every request sent
    // succeeded. With nothing changed it closes without sending anything. Removing a bound schema
    // (choosing None) removes the compliance state of every asset that inherits it, so it first
    // asks for the same confirmation as Remove on the database compliance overview, and sends
    // nothing (not even the save) until it is confirmed.
    const submit = async (unbindConfirmed = false) => {
        const selectedValue = (selectedSchema?.value as string | undefined) || null;
        const sendSave = savedState === null || !sameDatabaseFields(formState, savedState);
        const sendBinding =
            canBindComplianceSchema &&
            bindingStatus === "loaded" &&
            selectedValue !== initialSchemaValue;
        if (!sendSave && !sendBinding) {
            closeModal();
            return;
        }
        if (sendBinding && !selectedValue && !unbindConfirmed) {
            setConfirmUnbind(true);
            return;
        }

        setIsFormTouched(true);
        setInProgress(true);
        setFormError("");
        try {
            if (sendSave) {
                const fields = saveFields(formState, savedState);
                const res = savedState
                    ? await updateDatabase(fields)
                    : await createDatabase(fields);
                if (!res || !res[0]) {
                    // Display the actual error message from the API
                    setFormError(
                        (Array.isArray(res) && res[1]) ||
                            `Unable to ${createOrUpdate} ${Synonyms.database}`
                    );
                    return;
                }
                setSavedState({ ...formState });
                setReload(true);
            }

            if (sendBinding) {
                const [bound, message] = selectedValue
                    ? await bindSchemaToDatabase(formState.databaseId, selectedValue)
                    : await unbindSchemaFromDatabase(formState.databaseId);
                if (!bound) {
                    setFormError(
                        sendSave
                            ? `${Synonyms.Database} saved, but the compliance schema binding failed: ${message}`
                            : `The compliance schema binding failed: ${message}`
                    );
                    return;
                }
                setInitialSchemaValue(selectedValue);
            }

            // Every request sent succeeded. An edit form already holds what was saved.
            setOpen(false);
            if (!initState?.databaseId) resetCreateForm();
        } catch (err: any) {
            // Console logging only: a % specifier in the interpolated
            // value can at most garble this one log line; nothing is
            // executed, stored or returned from it.
            // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
            console.log(`${createOrUpdate} database error`, err);
            setFormError(err?.message || `Unable to ${createOrUpdate} ${Synonyms.database}`);
        } finally {
            setInProgress(false);
        }
    };

    return (
        <>
            {confirmUnbind && (
                <Modal
                    visible={confirmUnbind}
                    onDismiss={() => setConfirmUnbind(false)}
                    header={REMOVE_BINDING_HEADER}
                    closeAriaLabel="Close dialog"
                    footer={
                        <Box float="right">
                            <SpaceBetween direction="horizontal" size="xs">
                                <Button variant="link" onClick={() => setConfirmUnbind(false)}>
                                    Cancel
                                </Button>
                                <Button
                                    variant="primary"
                                    onClick={() => {
                                        setConfirmUnbind(false);
                                        submit(true);
                                    }}
                                >
                                    {REMOVE_BINDING_CONFIRM_LABEL}
                                </Button>
                            </SpaceBetween>
                        </Box>
                    }
                >
                    {removeBindingConfirmation(initialSchemaValue || "", formState.databaseId)}
                </Modal>
            )}
            <Modal
                onDismiss={closeModal}
                visible={open}
                closeAriaLabel="Close modal"
                footer={
                    <Box float="right">
                        <SpaceBetween direction="horizontal" size="xs">
                            <Button variant="link" onClick={closeModal}>
                                Cancel
                            </Button>
                            <Button
                                variant="primary"
                                onClick={() => submit()}
                                disabled={
                                    inProgress ||
                                    !(
                                        validateDatabaseName(formState.databaseId) === null &&
                                        validateDatabaseDescriptionLength(formState.description) ===
                                            null &&
                                        formState.defaultBucketId &&
                                        validateFileExtensions(
                                            formState.restrictFileUploadsToExtensions || ""
                                        ) === null
                                    )
                                }
                                data-testid={`${createOrUpdate}-database-button`}
                            >
                                {`${createOrUpdate} ${Synonyms.Database}`}
                            </Button>
                        </SpaceBetween>
                    </Box>
                }
                header={`${createOrUpdate} ${Synonyms.Database}`}
            >
                <form onSubmit={(e) => e.preventDefault()}>
                    <Form errorText={formError}>
                        <SpaceBetween direction="vertical" size="s">
                            <FormField
                                label={`${Synonyms.Database} Name`}
                                errorText={
                                    isFormTouched && validateDatabaseName(formState.databaseId)
                                }
                                constraintText="Required. 4-63 characters: letters, numbers, - and _ only."
                            >
                                <Input
                                    value={formState.databaseId}
                                    disabled={inProgress || savedState !== null}
                                    onChange={({ detail }) => {
                                        setIsFormTouched(true);
                                        setFormState({ ...formState, databaseId: detail.value });
                                    }}
                                    placeholder={`${Synonyms.Database} Name`}
                                    data-testid="database-name"
                                />
                            </FormField>
                            <FormField
                                label={`${Synonyms.Database} Description`}
                                constraintText="Required. Max 256 characters."
                                errorText={
                                    isFormTouched &&
                                    validateDatabaseDescriptionLength(formState.description)
                                }
                            >
                                <Textarea
                                    value={formState.description}
                                    disabled={inProgress}
                                    onChange={({ detail }) => {
                                        setIsFormTouched(true);
                                        setFormState({ ...formState, description: detail.value });
                                    }}
                                    rows={4}
                                    placeholder={`${Synonyms.Database} Description`}
                                    data-testid="database-desc"
                                />
                            </FormField>
                            <FormField
                                label="Default Bucket and Prefix"
                                constraintText={
                                    currentBucketNotListed
                                        ? undefined
                                        : `Required. Select a bucket and prefix for this ${Synonyms.database}.`
                                }
                                errorText={
                                    !formState.defaultBucketId
                                        ? noBucketAvailable
                                            ? NO_BUCKET_AVAILABLE_MESSAGE
                                            : isFormTouched
                                            ? "A default bucket is required"
                                            : null
                                        : null
                                }
                            >
                                {currentBucketNotListed && (
                                    <Box margin={{ bottom: "xs" }}>
                                        <span data-testid="database-bucket-current">
                                            Current bucket: {currentBucketLabel}
                                        </span>
                                    </Box>
                                )}
                                <Select
                                    selectedOption={selectedBucket}
                                    onChange={({ detail }) => {
                                        setIsFormTouched(true);
                                        setSelectedBucket(detail.selectedOption);
                                        setFormState({
                                            ...formState,
                                            defaultBucketId: detail.selectedOption.value || "",
                                        });
                                    }}
                                    options={buckets.map((bucket) => ({
                                        label: bucketOptionLabel(bucket),
                                        value: bucket.bucketId,
                                    }))}
                                    filteringType="auto"
                                    filteringPlaceholder="Find a bucket"
                                    placeholder={
                                        currentBucketNotListed
                                            ? "Keep the current bucket"
                                            : "Select a bucket"
                                    }
                                    empty={
                                        permissionsLoading || canListBuckets
                                            ? noBucketAvailable
                                                ? NO_BUCKET_AVAILABLE_MESSAGE
                                                : undefined
                                            : permissionsFailed
                                            ? "The permissions check failed, so the bucket list could not be loaded. Close and reopen this form to try again."
                                            : "Your role does not allow listing buckets."
                                    }
                                    loadingText="Loading buckets"
                                    statusType={loadingBuckets ? "loading" : "finished"}
                                    disabled={inProgress}
                                    data-testid="database-bucket"
                                />
                            </FormField>
                            <FormField
                                label="Restrict Metadata Outside Schemas"
                                description={`Restricts all metadata for components below this ${Synonyms.database} to only allow fields based on applied metadata schema. If no schema is applied, this option is disregarded.`}
                            >
                                <Checkbox
                                    checked={formState.restrictMetadataOutsideSchemas || false}
                                    onChange={({ detail }) => {
                                        setIsFormTouched(true);
                                        setFormState({
                                            ...formState,
                                            restrictMetadataOutsideSchemas: detail.checked,
                                        });
                                    }}
                                    disabled={inProgress}
                                >
                                    Enable metadata schema restrictions
                                </Checkbox>
                            </FormField>
                            <FormField
                                label="Restrict File Upload Extensions"
                                description="Restricts file uploads through web and CLI to specific extensions (comma-delimited). Use '.all' or leave blank to allow all extensions (except system-wide restrictions). Does not apply to files directly edited in the S3 bucket."
                                constraintText="Optional. Comma-separated list of extensions (e.g., .jpg,.png,.pdf)"
                                errorText={validateFileExtensions(
                                    formState.restrictFileUploadsToExtensions || ""
                                )}
                            >
                                <Input
                                    value={formState.restrictFileUploadsToExtensions || ""}
                                    onChange={({ detail }) => {
                                        setIsFormTouched(true);
                                        setFormState({
                                            ...formState,
                                            restrictFileUploadsToExtensions: detail.value,
                                        });
                                    }}
                                    placeholder="e.g., .jpg,.png,.pdf or leave blank for all"
                                    disabled={inProgress}
                                    data-testid="database-file-extensions"
                                />
                            </FormField>
                            {showCapabilities && (
                                <>
                                    <FormField
                                        label="Allowed capabilities"
                                        description={`Capabilities the ${Synonyms.assets} in this ${
                                            Synonyms.database
                                        } may use.${
                                            createOrUpdate === "Update"
                                                ? " Removing an allowed capability does not remove it from existing assets."
                                                : ""
                                        }`}
                                    >
                                        <Multiselect
                                            selectedOptions={capabilityOptions(
                                                allowedIds,
                                                false
                                            ).filter((o) => allowedIds.includes(o.value))}
                                            options={capabilityOptions(allowedIds, true)}
                                            placeholder={
                                                savedState === null &&
                                                formState.allowedAssetCapabilities === undefined
                                                    ? "Server default"
                                                    : "None"
                                            }
                                            disabled={inProgress}
                                            onChange={({ detail }) => {
                                                const next = detail.selectedOptions
                                                    .map((o) => o.value as string)
                                                    .sort();
                                                setIsFormTouched(true);
                                                setFormState({
                                                    ...formState,
                                                    allowedAssetCapabilities: next,
                                                    // A default must also be allowed.
                                                    ...(formState.defaultAssetCapabilities
                                                        ? {
                                                              defaultAssetCapabilities:
                                                                  formState.defaultAssetCapabilities.filter(
                                                                      (id) => next.includes(id)
                                                                  ),
                                                          }
                                                        : {}),
                                                });
                                            }}
                                            data-testid="database-allowed-capabilities"
                                        />
                                    </FormField>
                                    <FormField
                                        label={`On by default for new ${Synonyms.assets}`}
                                        description={`Allowed capabilities that a new ${Synonyms.asset} here gets unless its creator changes them.`}
                                    >
                                        <Multiselect
                                            selectedOptions={capabilityOptions(
                                                defaultIds,
                                                false
                                            ).filter((o) => defaultIds.includes(o.value))}
                                            options={capabilityOptions(allowedIds, false).filter(
                                                (o) =>
                                                    allowedIds.includes(o.value) &&
                                                    (capabilityRegistry.some(
                                                        (e) => e.id === o.value && e.available
                                                    ) ||
                                                        defaultIds.includes(o.value))
                                            )}
                                            placeholder="None"
                                            empty="Allow a capability first"
                                            disabled={inProgress}
                                            onChange={({ detail }) => {
                                                setIsFormTouched(true);
                                                setFormState({
                                                    ...formState,
                                                    defaultAssetCapabilities: detail.selectedOptions
                                                        .map((o) => o.value as string)
                                                        .sort(),
                                                });
                                            }}
                                            data-testid="database-default-capabilities"
                                        />
                                    </FormField>
                                </>
                            )}
                            {canBindComplianceSchema && (
                                <FormField
                                    label="Compliance Schema"
                                    description={`Bind a compliance schema to this ${Synonyms.database}. All ${Synonyms.assets} in the ${Synonyms.database} inherit this schema unless overridden at the ${Synonyms.asset} level. Offered: the GLOBAL schemas and those available to this ${Synonyms.database} only.`}
                                    constraintText="Optional. Schema can be changed later."
                                    errorText={bindingError || schemasError || undefined}
                                    secondaryControl={
                                        bindingError || schemasError ? (
                                            <Button
                                                onClick={() =>
                                                    setComplianceReadAttempt(
                                                        (attempt) => attempt + 1
                                                    )
                                                }
                                            >
                                                Retry
                                            </Button>
                                        ) : undefined
                                    }
                                >
                                    <Select
                                        selectedOption={selectedSchema}
                                        onChange={({ detail }) => {
                                            setIsFormTouched(true);
                                            setSelectedSchema(
                                                detail.selectedOption?.value
                                                    ? detail.selectedOption
                                                    : null
                                            );
                                        }}
                                        options={[
                                            ...(canUnbindComplianceSchema || !initialSchemaValue
                                                ? [
                                                      {
                                                          label: "None (no compliance schema)",
                                                          value: "",
                                                      },
                                                  ]
                                                : []),
                                            ...schemaOptions,
                                        ]}
                                        placeholder="Select a compliance schema"
                                        loadingText="Loading schemas"
                                        statusType={loadingSchemas ? "loading" : "finished"}
                                        disabled={inProgress || bindingStatus !== "loaded"}
                                        filteringType="auto"
                                        data-testid="database-compliance-schema"
                                    />
                                </FormField>
                            )}
                        </SpaceBetween>
                    </Form>
                </form>
            </Modal>
        </>
    );
}
