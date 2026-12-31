/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, {
    createContext,
    Dispatch,
    useContext,
    useEffect,
    useReducer,
    useState,
    useMemo,
    useCallback,
    useRef,
} from "react";
import {
    Box,
    Button,
    ColumnLayout,
    Container,
    FormField,
    Grid,
    Header,
    Input,
    Modal,
    ProgressBarProps,
    Select,
    SpaceBetween,
    StatusIndicatorProps,
    Textarea,
    TextContent,
    Wizard,
    Multiselect,
    Form,
    Link,
    Table,
    Popover,
    Icon,
} from "@cloudscape-design/components";
import { useNavigate, useParams } from "react-router";
import DatabaseSelector from "../../components/selectors/DatabaseSelector";
import { previewFileFormats, PREVIEW_FILE_PATTERN } from "../../common/constants/fileFormats";
import { MAX_PREVIEW_FILE_SIZE } from "../../constants/uploadLimits";
import { Metadata } from "../../components/single/Metadata";
import { OptionDefinition } from "@cloudscape-design/components/internal/components/option/interfaces";
import {
    validateNonZeroLengthTextAsYouType,
    validateRequiredTagTypeSelected,
    enforceableRequiredTagTypes,
    firstIncompleteRequiredStep,
} from "./validations";
import { DisplayKV, FileUpload } from "./components";
import AssetUploadWorkflow from "./AssetUploadWorkflow";
import { MetadataContainer } from "../../components/metadataV2";
import Synonyms from "../../synonyms";
import onSubmit, { onUploadRetry, UploadExecutionProps } from "./onSubmit";
import DragDropFileUpload from "../../components/form/DragDropFileUpload";
import UploadPreview, {
    blockingReason,
    formatBytes,
    FolderModeChoice,
    selectionNotes,
    ViewFilter,
} from "../../components/form/UploadPreview";
import FileSelectionLayout from "../../features/transfers/components/FileSelectionLayout";
import UploadCallouts, { UploadCallout } from "../../features/transfers/components/UploadCallouts";
import UploadReview from "./UploadReview";
import { buildReviewModel, ReviewComplianceSchema } from "./reviewModel";
import { readCompletionMode } from "../../transfers/completionPreference";
import { uploadSessionsEnabled } from "../../transfers";
import UploadActionBar from "../../features/transfers/components/UploadActionBar";
import CompletionModeChoice from "../../features/transfers/components/CompletionModeChoice";
import { selectionSummary, UPLOAD_FORM_COPY, COMPLETION_MODE_COPY } from "../../transfers/copy";
import {
    FolderNameMode,
    UploadRoot,
    isSingleFolderSelection,
    planUploadPaths,
    removeFromRoots,
} from "../../components/form/uploadPaths";
import { plannedToUploadItems } from "./uploadSelection";
import { FileUploadTable, FileUploadTableItem, shortenBytes } from "./FileUploadTable";
import { fetchDatabase, fetchTagsForAsset, fetchTagTypesForAsset } from "../../services/APIService";
import { buildTagOptionGroups } from "../../common/utils/tagOptions";
import {
    bindableSchemas,
    fetchComplianceSchemas,
    bindSchemaToAsset,
} from "../../services/ComplianceService";
import { useAllowedRoutes } from "../../features/orchestration/permissions/useAllowedRoutes";
import type { SelectProps } from "@cloudscape-design/components";
import { TagType } from "../Tag/TagType.interface";
import { AssetLinksTab } from "../../components/asset/tabs/AssetLinksTab";
import Alert from "@cloudscape-design/components/alert";
import type { NonCancelableCustomEvent } from "@cloudscape-design/components/interfaces";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import {
    getPreviewFileExtension,
    isPreviewExtensionAllowed,
    parseAllowedExtensions,
} from "../../utils/fileExtensionValidation";
import { usePageTitle } from "../../hooks/usePageTitle";

const previewFileFormatsStr = previewFileFormats.join(", ");

/** The wizard step that holds the file picker and its own action bar (0-based). */
const FILE_STEP_INDEX = 3;
/**
 * The wizard footer's actions. The file step has its own Cancel and Next in the action bar above the
 * list, so the footer shows only Previous there: one set of controls, not two. Other steps keep the
 * wizard's own footer (undefined).
 */
export const wizardFooterActions = (activeStepIndex: number): React.ReactNode =>
    // Cancel, Previous, Skip, Next and the final Create and Upload are in the action row at the top of
    // every step (#1528, owner UAT 2026-12-30 and 2026-12-31), so the wizard's own footer is empty.
    // `activeStepIndex` stays a parameter so a step that needs the footer can bring it back.
    activeStepIndex <= REVIEW_STEP_INDEX ? <></> : undefined;

/** The review step: the wizard's last. */
export const REVIEW_STEP_INDEX = 4;
/** Whether each step is optional, in step order (the `isOptional` of the wizard's steps). */
const STEP_OPTIONAL = [false, false, true, true, false];
const STEP_COUNT = STEP_OPTIONAL.length;

/**
 * The step the wizard's "Skip to" action goes to from `activeStepIndex`, or -1 when none is offered:
 * the next required step, when that is more than one step ahead (the rule the wizard applies).
 */
export const wizardSkipTarget = (activeStepIndex: number): number => {
    let next = activeStepIndex;
    do {
        next += 1;
    } while (next < STEP_COUNT - 1 && STEP_OPTIONAL[next]);
    return next > activeStepIndex + 1 ? next : -1;
};

// Compliance routes behind the schema-binding field.
const COMPLIANCE_SCHEMAS_API_ROUTE = "/compliance/schemas";
const COMPLIANCE_BIND_ASSET_API_ROUTE = "/compliance/bind/{databaseId}/{assetId}";
const assetOptions: { label: string; value: string }[] = [];
let assetTags: string[] = [];

export interface DatabaseInfo {
    bucketName?: string;
    baseAssetsPrefix?: string;
    complianceSchemaName?: string;
    complianceAutoEval?: boolean;
}

/** The fields of a database record the review step shows. */
export const databaseInfoFrom = (database: any): DatabaseInfo | undefined =>
    database && typeof database === "object"
        ? {
              bucketName: database.bucketName || undefined,
              baseAssetsPrefix: database.baseAssetsPrefix || undefined,
              complianceSchemaName: database.complianceSchemaName || undefined,
              complianceAutoEval: database.complianceAutoEval ?? undefined,
          }
        : undefined;

export class AssetDetail {
    isMultiFile = false;
    assetId?: string;
    assetName?: string;
    databaseId?: string;
    restrictMetadataOutsideSchemas?: boolean;
    restrictFileUploadsToExtensions?: string;
    description?: string;
    frontendTags?: { label: string; value: string }[];
    tags?: string[];
    assetLinksFe?: {
        parents?: any[];
        child?: any[];
        related?: any[];
    };
    assetLinks?: {
        parents?: any[];
        child?: any[];
        related?: any[];
    };
    assetLinksMetadata?: {
        parents?: { [assetId: string]: any[] };
        child?: { [assetId: string]: any[] };
        related?: { [assetId: string]: any[] };
    };
    key?: string;
    isDistributable?: boolean;
    complianceSchemaName?: string;
    /** What the chosen database record says; shown on the review step only, never sent (#1528). */
    databaseInfo?: DatabaseInfo;
    specifiedPipelines?: string[];
    previewLocation?: {
        Key?: string;
    };
    Asset?: FileUploadTableItem[];
    /** Create Asset: what the user added; Asset holds the files derived from it (#1462). */
    UploadRoots?: UploadRoot[];
    /** Create Asset: the single-folder override ("auto" = the flow's default). */
    folderNameMode?: FolderNameMode;
    Preview?: File | null;
}

type UpdateAssetIdAction = {
    type: "UPDATE_ASSET_ID";
    payload: string;
};

type UpdateAssetDatabaseAction = {
    type: "UPDATE_ASSET_DATABASE";
    payload: {
        databaseId: string;
        restrictMetadataOutsideSchemas?: boolean;
        restrictFileUploadsToExtensions?: string;
        databaseInfo?: DatabaseInfo;
    };
};

type UpdateAssetDistributableAction = {
    type: "UPDATE_ASSET_DISTRIBUTABLE";
    payload: boolean;
};

type UpdateAssetDescription = {
    type: "UPDATE_ASSET_DESCRIPTION";
    payload: string;
};
type UpdateAssetTags = {
    type: "UPDATE_ASSET_TAGS";
    payload: string[];
};
type UpdateAssetFrontendTags = {
    type: "UPDATE_ASSET_FRONTEND_TAGS";
    payload: { label: string; value: string }[];
};
type UpdateAssetLinksFe = {
    type: "UPDATE_ASSET_LINKS_FE";
    payload: {
        parents: string[];
        child: string[];
        related: string[];
    };
};
type UpdateAssetLinks = {
    type: "UPDATE_ASSET_LINKs";
    payload: {
        parents: string[];
        child: string[];
        related: string[];
    };
};

type UpdateAssetLinksMetadata = {
    type: "UPDATE_ASSET_LINKS_METADATA";
    payload: {
        parents?: { [assetId: string]: any[] };
        child?: { [assetId: string]: any[] };
        related?: { [assetId: string]: any[] };
    };
};

type UpdateAssetType = {
    type: "UPDATE_ASSET_TYPE";
    payload: string;
};

type UpdateAssetPipelines = {
    type: "UPDATE_ASSET_PIPELINES";
    payload: string[];
};

type UpdateAssetPreviewLocation = {
    type: "UPDATE_ASSET_PREVIEW_LOCATION";
    payload: {
        Key?: string;
    };
};

type UpdateAssetPreview = {
    type: "UPDATE_ASSET_PREVIEW";
    payload: File | null;
};

type UpdateAssetUploadSelection = {
    type: "UPDATE_ASSET_UPLOAD_SELECTION";
    payload: { roots: UploadRoot[]; folderNameMode: FolderNameMode };
};

type UpdateAssetFiles = {
    type: "UPDATE_ASSET_FILES";
    payload: FileUploadTableItem[];
};

type UpdateAssetName = {
    type: "UPDATE_ASSET_NAME";
    payload: string;
};

type UpdateAssetKey = {
    type: "UPDATE_ASSET_KEY";
    payload: string;
};

type UpdateAssetIsMultiFile = {
    type: "UPDATE_ASSET_IS_MULTI_FILE";
    payload: boolean;
};

type UpdateAssetComplianceSchema = {
    type: "UPDATE_ASSET_COMPLIANCE_SCHEMA";
    payload: string | undefined;
};

type AssetDetailAction =
    | UpdateAssetIdAction
    | UpdateAssetDatabaseAction
    | UpdateAssetDistributableAction
    | UpdateAssetDescription
    | UpdateAssetTags
    | UpdateAssetFrontendTags
    | UpdateAssetLinksFe
    | UpdateAssetLinks
    | UpdateAssetLinksMetadata
    | UpdateAssetType
    | UpdateAssetPipelines
    | UpdateAssetPreviewLocation
    | UpdateAssetPreview
    | UpdateAssetUploadSelection
    | UpdateAssetFiles
    | UpdateAssetName
    | UpdateAssetKey
    | UpdateAssetIsMultiFile
    | UpdateAssetComplianceSchema;

export const assetDetailReducer = (
    assetDetailState: AssetDetail,
    assetDetailAction: AssetDetailAction
): AssetDetail => {
    switch (assetDetailAction.type) {
        case "UPDATE_ASSET_ID":
            return {
                ...assetDetailState,
                assetId: assetDetailAction.payload,
            };
        case "UPDATE_ASSET_DATABASE":
            return {
                ...assetDetailState,
                databaseId: assetDetailAction.payload.databaseId,
                // The schemas offered depend on the database, so a choice made for another one
                // is dropped.
                complianceSchemaName:
                    assetDetailAction.payload.databaseId === assetDetailState.databaseId
                        ? assetDetailState.complianceSchemaName
                        : undefined,
                restrictMetadataOutsideSchemas:
                    assetDetailAction.payload.restrictMetadataOutsideSchemas || false,
                restrictFileUploadsToExtensions:
                    assetDetailAction.payload.restrictFileUploadsToExtensions || "",
                databaseInfo: assetDetailAction.payload.databaseInfo,
            };
        case "UPDATE_ASSET_DISTRIBUTABLE":
            return {
                ...assetDetailState,
                isDistributable: assetDetailAction.payload,
            };
        case "UPDATE_ASSET_DESCRIPTION":
            return {
                ...assetDetailState,
                description: assetDetailAction.payload,
            };
        case "UPDATE_ASSET_TAGS":
            return {
                ...assetDetailState,
                tags: assetDetailAction.payload,
            };
        case "UPDATE_ASSET_FRONTEND_TAGS":
            return {
                ...assetDetailState,
                frontendTags: assetDetailAction.payload,
            };
        case "UPDATE_ASSET_LINKS_FE":
            return {
                ...assetDetailState,
                assetLinksFe: assetDetailAction.payload,
            };
        case "UPDATE_ASSET_LINKs":
            return {
                ...assetDetailState,
                assetLinks: assetDetailAction.payload,
            };
        case "UPDATE_ASSET_LINKS_METADATA":
            return {
                ...assetDetailState,
                assetLinksMetadata: assetDetailAction.payload,
            };

        case "UPDATE_ASSET_PIPELINES":
            return {
                ...assetDetailState,
                specifiedPipelines: assetDetailAction.payload,
            };

        case "UPDATE_ASSET_PREVIEW_LOCATION":
            return {
                ...assetDetailState,
                previewLocation: assetDetailAction.payload,
            };
        case "UPDATE_ASSET_PREVIEW":
            return {
                ...assetDetailState,
                Preview: assetDetailAction.payload,
            };

        case "UPDATE_ASSET_UPLOAD_SELECTION":
            return {
                ...assetDetailState,
                UploadRoots: assetDetailAction.payload.roots,
                folderNameMode: assetDetailAction.payload.folderNameMode,
            };

        case "UPDATE_ASSET_FILES":
            return {
                ...assetDetailState,
                Asset: assetDetailAction.payload,
            };

        case "UPDATE_ASSET_NAME":
            return {
                ...assetDetailState,
                assetName: assetDetailAction.payload,
            };

        case "UPDATE_ASSET_KEY":
            return {
                ...assetDetailState,
                key: assetDetailAction.payload,
            };
        case "UPDATE_ASSET_IS_MULTI_FILE":
            return {
                ...assetDetailState,
                isMultiFile: assetDetailAction.payload,
            };
        case "UPDATE_ASSET_COMPLIANCE_SCHEMA":
            return {
                ...assetDetailState,
                complianceSchemaName: assetDetailAction.payload,
            };
        default:
            return assetDetailState;
    }
};

/**
 * Binds the compliance schema chosen on Create Asset to the asset just created. Returns what the
 * completion screen says when the API refuses the bind, or null when there is nothing to report
 * (the bind succeeded, or the asset inherits its database's schema).
 */
export const bindComplianceSchemaAfterCreate = async (
    assetDetail: AssetDetail,
    assetId: string | undefined
): Promise<string | null> => {
    if (!assetDetail.complianceSchemaName || !assetDetail.databaseId || !assetId) return null;
    const [bound, message] = await bindSchemaToAsset(
        assetDetail.databaseId,
        assetId,
        assetDetail.complianceSchemaName
    );
    return bound
        ? null
        : `${Synonyms.Asset} created; the compliance schema was not bound: ${message}`;
};

export type AssetDetailContextType = {
    assetDetailState: AssetDetail;
    assetDetailDispatch: Dispatch<AssetDetailAction>;
};

/**
 * The wizard's own asset-detail context, distinct from the one in `src/context/AssetDetailContext.ts`
 * that the asset detail page uses. Exported so a step can be mounted against a controlled state
 * rather than only through the whole wizard.
 */
export const AssetDetailContext = createContext<AssetDetailContextType | undefined>(undefined);

const isDistributableOptions: OptionDefinition[] = [
    { label: "Yes", value: "true" },
    { label: "No", value: "false" },
];

const CancelButtonModal = ({
    onDismiss,
    visible,
}: {
    onDismiss: (dismiss: boolean) => void;
    visible: boolean;
}) => {
    const navigate = useNavigate();
    return (
        <Modal
            onDismiss={() => onDismiss(false)}
            visible={visible}
            footer={
                <Box float="right">
                    <SpaceBetween direction="horizontal" size="xs">
                        <Button variant="link" onClick={() => onDismiss(false)}>
                            Cancel
                        </Button>
                        <Button variant="primary" onClick={() => navigate("/assets")}>
                            Ok
                        </Button>
                    </SpaceBetween>
                </Box>
            }
            header="Do you want to cancel"
        >
            All unsaved changes will be lost
        </Modal>
    );
};

interface AssetPrimaryInfoProps {
    setValid: (validity: boolean) => void;
    showErrors: boolean;
}
interface AssetLinkingProps {
    setValid: (validity: boolean) => void;
    showErrors: boolean;
}

export const AssetPrimaryInfo = ({ setValid, showErrors }: AssetPrimaryInfoProps) => {
    const assetDetailContext = useContext(AssetDetailContext) as AssetDetailContextType;
    const { assetDetailState, assetDetailDispatch } = assetDetailContext;
    const [validationText, setValidationText] = useState<{
        assetId?: string;
        databaseId?: string;
        description?: string;
        tags?: string;
    }>({});
    const [selectedTags, setSelectedTags] = useState<OptionDefinition[]>(
        assetDetailState.frontendTags as OptionDefinition[]
    );
    const [constraintText, setConstraintText] = useState<{
        tags?: string;
    }>({});
    const [tagsValid, setTagsValid] = useState(true);
    const [loadError, setLoadError] = useState<string | null>(null);
    // Component state rather than module-level `let`s: the picker options, the announced constraint
    // and the validator all derive from the same fetch, so they have to change together.
    const [tagTypes, setTagTypes] = useState<TagType[]>([]);
    const [tagOptions, setTagOptions] = useState<any[]>([]);
    // An empty `tagTypes` reads as "this database has no required tag types", which is also what it
    // holds before the fetch settles. `tagsLoaded` separates the two so the step is not reported
    // valid on a requirement that is merely unknown.
    const [tagsLoaded, setTagsLoaded] = useState(false);
    const { databaseId: routeDatabaseId } = useParams<{ databaseId: string }>();
    const databaseChosen = useRef(false);

    // `/upload/:databaseId` preselects that database, with the upload restrictions the selector
    // would carry, once its record loads. A database the caller cannot read leaves the choice to
    // them, and neither a database the form already holds nor one picked meanwhile is replaced.
    useEffect(() => {
        if (!routeDatabaseId || assetDetailState.databaseId) return;
        let cancelled = false;
        fetchDatabase({ databaseId: routeDatabaseId }).then((database: any) => {
            if (cancelled || databaseChosen.current) return;
            if (!database || typeof database !== "object") return;
            if (database.databaseId !== routeDatabaseId) return;
            assetDetailDispatch({
                type: "UPDATE_ASSET_DATABASE",
                payload: {
                    databaseId: routeDatabaseId,
                    restrictMetadataOutsideSchemas:
                        database.restrictMetadataOutsideSchemas || false,
                    restrictFileUploadsToExtensions: database.restrictFileUploadsToExtensions || "",
                    databaseInfo: databaseInfoFrom(database),
                },
            });
        });
        return () => {
            cancelled = true;
        };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [routeDatabaseId]);

    // Compliance schema binding: the field is shown only when the caller may list schemas and
    // bind one to the new asset.
    const { can: canCallRoute } = useAllowedRoutes({ databaseId: assetDetailState?.databaseId });
    const canBindComplianceSchema =
        canCallRoute("GET", COMPLIANCE_SCHEMAS_API_ROUTE) &&
        canCallRoute("PUT", COMPLIANCE_BIND_ASSET_API_ROUTE);
    const [schemaOptions, setSchemaOptions] = useState<SelectProps.Option[]>([]);
    const [loadingSchemas, setLoadingSchemas] = useState(false);
    // Why the schemas could not be read, or null; the field then offers only Inherit.
    const [schemasError, setSchemasError] = useState<string | null>(null);
    // The choice lives in the form state, which drops it when the database changes.
    const selectedSchema: SelectProps.Option | null = assetDetailState.complianceSchemaName
        ? {
              label: assetDetailState.complianceSchemaName,
              value: assetDetailState.complianceSchemaName,
          }
        : null;

    useEffect(() => {
        if (!canBindComplianceSchema) return;
        // The schemas offered depend on the database, so there is nothing to offer before one is
        // chosen (on `/upload/:databaseId`, before its record has loaded).
        if (!assetDetailState?.databaseId) {
            setSchemaOptions([]);
            setSchemasError(null);
            setLoadingSchemas(false);
            return;
        }
        let cancelled = false;
        const loadSchemas = async () => {
            setLoadingSchemas(true);
            setSchemasError(null);
            const [success, result] = await fetchComplianceSchemas(assetDetailState.databaseId);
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
                setSchemasError(
                    `Could not load the compliance schemas${
                        typeof result === "string" && result ? `: ${result}` : "."
                    }`
                );
            }
            setLoadingSchemas(false);
        };
        loadSchemas();
        return () => {
            cancelled = true;
        };
    }, [canBindComplianceSchema, assetDetailState?.databaseId]);

    useEffect(() => {
        if (!assetDetailState.tags) {
            assetDetailDispatch({
                type: "UPDATE_ASSET_TAGS",
                payload: [],
            });
        }
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    useEffect(() => {
        const validation = {
            assetId: validateNonZeroLengthTextAsYouType(assetDetailState.assetId),
            databaseId: validateNonZeroLengthTextAsYouType(assetDetailState.databaseId),
            description: validateNonZeroLengthTextAsYouType(assetDetailState.description),
            tags: validateRequiredTagTypeSelected(assetDetailState.tags, tagTypes),
        };
        setValidationText(validation);

        // Handle displaying error when tag is selected
        if (validation.tags && assetDetailState?.tags?.length) {
            // If the validation.tags string contains text and there are selected tags, it is not valid
            setTagsValid(false);
        }

        const isValid =
            tagsLoaded &&
            !(
                validation.assetId ||
                validation.databaseId ||
                validation.description ||
                validation.tags
            );
        setValid(isValid);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [
        assetDetailState.assetId,
        assetDetailState.databaseId,
        assetDetailState.description,
        assetDetailState.tags,
        tagTypes,
        tagsLoaded,
    ]);

    // Tag types and tags are both scoped to GLOBAL + the selected database, matching the backend's
    // required-tag validation. An unscoped list announces required types from other databases that
    // the correctly-scoped picker can never offer, which leaves the step permanently invalid.
    //
    // The database is chosen inside THIS component, so the fetch is keyed on it; a `[]` dependency
    // list would only ever see the initial `undefined`. `requestSeq` drops a late reply from an
    // earlier database — the unscoped/wider query is the slower one, so without it the picker can end
    // up holding tags the create call will reject.
    const selectedDatabaseId = assetDetailState?.databaseId;
    const requestSeq = useRef(0);
    useEffect(() => {
        const databaseId = selectedDatabaseId;
        const seq = ++requestSeq.current;

        if (!databaseId) {
            setTagTypes([]);
            setTagOptions([]);
            setConstraintText({});
            setTagsLoaded(false);
            return;
        }

        // Reset before the request so a switch to another database re-opens the gate rather than
        // validating against the previous database's requirements.
        setTagsLoaded(false);

        Promise.all([fetchTagTypesForAsset({ databaseId }), fetchTagsForAsset({ databaseId })])
            .then(([typesRes, tagsRes]) => {
                if (seq !== requestSeq.current) return;

                // Each service returns an array on success, or an error message string / false on
                // failure. Surface failures instead of silently leaving the form blank.
                if (!Array.isArray(typesRes) || !Array.isArray(tagsRes)) {
                    const failed = !Array.isArray(typesRes) ? typesRes : tagsRes;
                    setTagTypes([]);
                    setTagOptions([]);
                    setConstraintText({});
                    setLoadError(
                        typeof failed === "string" && failed.trim() !== ""
                            ? failed
                            : "Failed to load tags. Please try refreshing the page."
                    );
                    // Settled, so the step is releasable: the requirements cannot be computed here
                    // and the create call remains the authority on them.
                    setTagsLoaded(true);
                    return;
                }

                setTagTypes(typesRes);
                // Grouped, scope-labelled and ordered by the shared helper so this picker and the
                // asset edit form present tags identically. The grouping metadata comes from the
                // types just fetched: the `tagTypes` localStorage entry another page happens to
                // write is absent on a fresh browser, which left every group ungrouped.
                setTagOptions(buildTagOptionGroups(tagsRes, typesRes));

                // A required tag type with no tags cannot be satisfied, so it is not announced as a
                // constraint either — the same set the validator enforces.
                const requiredTagTypes = enforceableRequiredTagTypes(typesRes);
                if (requiredTagTypes.length) {
                    setConstraintText({
                        tags:
                            "The following tag types, listed in parentheses, require at least one selection: " +
                            requiredTagTypes.map((tagType) => tagType.tagTypeName).join(", "),
                    });
                } else {
                    setConstraintText({});
                }

                setTagsLoaded(true);
            })
            .catch((error: any) => {
                if (seq !== requestSeq.current) return;
                setTagTypes([]);
                setTagOptions([]);
                setConstraintText({});
                setLoadError(
                    error?.message || "Failed to load tags. Please try refreshing the page."
                );
                setTagsLoaded(true);
            });
    }, [selectedDatabaseId]);

    return (
        <Container header={<Header variant="h2">{Synonyms.Asset} Details</Header>}>
            <SpaceBetween direction="vertical" size="l">
                {loadError && (
                    <Alert
                        type="error"
                        dismissible
                        onDismiss={() => setLoadError(null)}
                        header="Error loading form data"
                    >
                        {loadError}
                    </Alert>
                )}
                <FormField
                    label={`${Synonyms.Asset} Name`}
                    errorText={showErrors && validationText.assetId}
                >
                    <Input
                        value={assetDetailState.assetId || ""}
                        data-testid="assetid-input"
                        onChange={(e) => {
                            assetDetailDispatch({
                                type: "UPDATE_ASSET_ID",
                                payload: e.detail.value,
                            });
                            // Also update the assetName property
                            assetDetailDispatch({
                                type: "UPDATE_ASSET_NAME",
                                payload: e.detail.value,
                            });
                        }}
                    />
                </FormField>

                <FormField
                    label={Synonyms.Database}
                    errorText={showErrors && validationText.databaseId}
                >
                    <DatabaseSelector
                        disableDisconnected
                        onChange={(x: any) => {
                            databaseChosen.current = true;
                            assetDetailDispatch({
                                type: "UPDATE_ASSET_DATABASE",
                                payload: {
                                    databaseId: x.detail.selectedOption.value,
                                    restrictMetadataOutsideSchemas:
                                        x.detail.selectedDatabase?.restrictMetadataOutsideSchemas ||
                                        false,
                                    restrictFileUploadsToExtensions:
                                        x.detail.selectedDatabase
                                            ?.restrictFileUploadsToExtensions || "",
                                    databaseInfo: databaseInfoFrom(x.detail.selectedDatabase),
                                },
                            });
                        }}
                        selectedOption={{
                            label: assetDetailState.databaseId,
                            value: assetDetailState.databaseId,
                        }}
                        data-testid="database-selector"
                    />
                </FormField>

                {canBindComplianceSchema && (
                    <FormField
                        label="Compliance Schema"
                        description={`Override the ${Synonyms.database}-level compliance schema for this ${Synonyms.asset}. Leave empty to inherit from the ${Synonyms.database}. Offered: the GLOBAL schemas and those available to the chosen ${Synonyms.database} only.`}
                        constraintText={`Optional. ${Synonyms.Asset}-level binding overrides ${Synonyms.database}-level.`}
                        errorText={schemasError}
                    >
                        <Select
                            selectedOption={selectedSchema}
                            onChange={({ detail }) => {
                                assetDetailDispatch({
                                    type: "UPDATE_ASSET_COMPLIANCE_SCHEMA",
                                    payload: detail.selectedOption.value || undefined,
                                });
                            }}
                            options={[
                                { label: `Inherit from ${Synonyms.database}`, value: "" },
                                ...schemaOptions,
                            ]}
                            placeholder={
                                assetDetailState.databaseId
                                    ? `Inherit from ${Synonyms.database}`
                                    : `Choose a ${Synonyms.database} first`
                            }
                            disabled={!assetDetailState.databaseId}
                            loadingText="Loading schemas"
                            statusType={loadingSchemas ? "loading" : "finished"}
                            filteringType="auto"
                            data-testid="asset-compliance-schema"
                        />
                    </FormField>
                )}

                <FormField
                    label={
                        <span style={{ display: "inline-flex", alignItems: "center", gap: "4px" }}>
                            Is Distributable?
                            <Popover
                                dismissButton={false}
                                position="top"
                                size="medium"
                                triggerType="custom"
                                content={
                                    <Box padding="s">
                                        <strong>Distributable:</strong> Indicates whether the asset
                                        is enabled to allow file downloads.
                                    </Box>
                                }
                            >
                                <span style={{ cursor: "help", color: "var(--vams-color-info)" }}>
                                    <Icon name="status-info" size="small" />
                                </span>
                            </Popover>
                        </span>
                    }
                >
                    <Select
                        options={isDistributableOptions}
                        selectedOption={
                            isDistributableOptions
                                .filter(
                                    (o) =>
                                        (assetDetailState.isDistributable === false
                                            ? "No"
                                            : "Yes") === o.label
                                )
                                .pop() || isDistributableOptions[0]
                        }
                        onChange={({ detail }) => {
                            assetDetailDispatch({
                                type: "UPDATE_ASSET_DISTRIBUTABLE",
                                payload: detail.selectedOption.label === "Yes",
                            });
                        }}
                        filteringType="auto"
                        selectedAriaLabel="Selected"
                        data-testid="isDistributable-select"
                    />
                </FormField>

                <FormField
                    label="Description"
                    constraintText="Minimum 4 characters"
                    errorText={showErrors && validationText.description}
                >
                    <Textarea
                        value={assetDetailState.description || ""}
                        onChange={(e) => {
                            assetDetailDispatch({
                                type: "UPDATE_ASSET_DESCRIPTION",
                                payload: e.detail.value,
                            });
                        }}
                        data-testid="asset-description-textarea"
                    />
                </FormField>

                <FormField
                    label="Tags"
                    constraintText={
                        selectedDatabaseId && !tagsLoaded ? (
                            <StatusIndicator type="loading">
                                Loading tag requirements
                            </StatusIndicator>
                        ) : (
                            constraintText.tags
                        )
                    }
                    errorText={showErrors || !tagsValid ? validationText.tags : null}
                >
                    <Multiselect
                        statusType={selectedDatabaseId && !tagsLoaded ? "loading" : "finished"}
                        loadingText="Loading tags"
                        selectedOptions={selectedTags}
                        onChange={({ detail }) => {
                            assetTags = [];
                            detail.selectedOptions.forEach((x: any) => {
                                assetTags.push(x.value);
                            });
                            setSelectedTags(detail.selectedOptions as OptionDefinition[]);
                            assetDetailDispatch({
                                type: "UPDATE_ASSET_TAGS",
                                payload: assetTags,
                            });
                            assetDetailDispatch({
                                type: "UPDATE_ASSET_FRONTEND_TAGS",
                                payload: detail.selectedOptions as {
                                    label: string;
                                    value: string;
                                }[],
                            });
                        }}
                        placeholder="Tags"
                        options={tagOptions}
                        data-testid="tags-multiselect"
                    />
                </FormField>
            </SpaceBetween>
        </Container>
    );
};

const AssetLinkingInfo = ({ setValid, showErrors }: AssetLinkingProps) => {
    const assetDetailContext = useContext(AssetDetailContext) as AssetDetailContextType;
    const { assetDetailState, assetDetailDispatch } = assetDetailContext;

    // Use ref to track previous data and prevent update loops
    const prevAssetLinksRef = useRef<string>();
    const isInitializedRef = useRef(false);

    // Handle asset links change from the new component - use useCallback to prevent recreation
    const handleAssetLinksChange = useCallback(
        (newAssetLinks: any) => {
            // Serialize the new data to compare with previous
            const newDataStr = JSON.stringify(newAssetLinks);

            // Only update if data actually changed
            if (prevAssetLinksRef.current === newDataStr) {
                return;
            }

            console.log(
                "handleAssetLinksChange called with:",
                JSON.stringify(newAssetLinks, null, 2)
            );

            prevAssetLinksRef.current = newDataStr;

            // Update the asset detail state with the new links and metadata
            assetDetailDispatch({
                type: "UPDATE_ASSET_LINKS_FE",
                payload: newAssetLinks.assetLinksFe,
            });
            assetDetailDispatch({
                type: "UPDATE_ASSET_LINKs",
                payload: newAssetLinks.assetLinks,
            });

            // Store the metadata in the asset detail state using proper dispatch
            if (newAssetLinks.assetLinksMetadata) {
                console.log("Updating asset links metadata:", newAssetLinks.assetLinksMetadata);
                assetDetailDispatch({
                    type: "UPDATE_ASSET_LINKS_METADATA",
                    payload: newAssetLinks.assetLinksMetadata,
                });
            }
        },
        [assetDetailDispatch]
    );

    // Convert existing data to new format - only create once on mount
    const initialData = useMemo(() => {
        // Only create initial data once when component mounts
        if (isInitializedRef.current) {
            // Return a stable reference after initialization
            return {
                assetLinksFe: {
                    parents: assetDetailState.assetLinksFe?.parents || [],
                    child: assetDetailState.assetLinksFe?.child || [],
                    related: assetDetailState.assetLinksFe?.related || [],
                },
                assetLinks: {
                    parents: assetDetailState.assetLinks?.parents || [],
                    child: assetDetailState.assetLinks?.child || [],
                    related: assetDetailState.assetLinks?.related || [],
                },
                assetLinksMetadata: {
                    parents: assetDetailState.assetLinksMetadata?.parents || {},
                    child: assetDetailState.assetLinksMetadata?.child || {},
                    related: assetDetailState.assetLinksMetadata?.related || {},
                },
            };
        }

        // First time initialization
        const data = {
            assetLinksFe: {
                parents: assetDetailState.assetLinksFe?.parents || [],
                child: assetDetailState.assetLinksFe?.child || [],
                related: assetDetailState.assetLinksFe?.related || [],
            },
            assetLinks: {
                parents: assetDetailState.assetLinks?.parents || [],
                child: assetDetailState.assetLinks?.child || [],
                related: assetDetailState.assetLinks?.related || [],
            },
            assetLinksMetadata: {
                parents: assetDetailState.assetLinksMetadata?.parents || {},
                child: assetDetailState.assetLinksMetadata?.child || {},
                related: assetDetailState.assetLinksMetadata?.related || {},
            },
        };

        isInitializedRef.current = true;
        prevAssetLinksRef.current = JSON.stringify(data);
        return data;
    }, []); // Empty dependency array - only create once

    return (
        <AssetLinksTab
            mode="upload"
            setValid={setValid}
            showErrors={showErrors}
            onAssetLinksChange={handleAssetLinksChange}
            initialData={initialData}
            databaseId={assetDetailState.databaseId}
            restrictMetadataOutsideSchemas={assetDetailState.restrictMetadataOutsideSchemas}
        />
    );
};

const AssetMetadataInfo = ({
    metadata,
    setMetadata,
    showErrors,
    setValid,
}: {
    metadata: Metadata;
    setMetadata: (metadata: Metadata) => void;
    showErrors: boolean;
    setValid: (v: boolean) => void;
}) => {
    const assetDetailContext = useContext(AssetDetailContext) as AssetDetailContextType;
    const { assetDetailState } = assetDetailContext;
    const [hasPendingChanges, setHasPendingChanges] = useState(false);
    // Starts unfilled: MetadataContainer reports its required-field state only once the schema
    // fetch has settled, so anything before that is unknown rather than satisfied.
    const [hasRequiredFieldsFilled, setHasRequiredFieldsFilled] = useState(false);

    // Memoize the metadata array to prevent creating new array on every render
    const metadataArray = useMemo(() => {
        return Object.entries(metadata).map(([key, value]) => {
            // Check if value is an object with metadataValue and metadataValueType
            if (typeof value === "object" && value !== null && "metadataValue" in value) {
                return {
                    metadataKey: key,
                    metadataValue: (value as any).metadataValue,
                    metadataValueType: (value as any).metadataValueType || "string",
                };
            }
            // Otherwise treat as simple string value
            return {
                metadataKey: key,
                metadataValue: String(value),
                metadataValueType: "string" as const,
            };
        });
    }, [metadata]);

    // Memoize the change handler to prevent creating new function on every render
    const handleMetadataChange = useCallback(
        (data: any[]) => {
            const metadataObj: Metadata = {};
            data.forEach((item) => {
                if (item.metadataKey) {
                    // Store the full metadata record (with type) as the value
                    metadataObj[item.metadataKey] = {
                        metadataValue: item.metadataValue || "",
                        metadataValueType: item.metadataValueType || "string",
                    } as any;
                }
            });
            setMetadata(metadataObj);
        },
        [setMetadata]
    );

    // Handle changes to pending changes state from MetadataContainer
    // Use useCallback with empty deps to ensure stable reference
    const handleHasChangesChange = useCallback((hasChanges: boolean) => {
        setHasPendingChanges(hasChanges);
    }, []);

    // Handle changes to validation state from MetadataContainer
    // Use useCallback with empty deps to ensure stable reference
    const handleValidationChange = useCallback((isValid: boolean) => {
        setHasRequiredFieldsFilled(isValid);
    }, []);

    // Use ref to track previous validation state to prevent unnecessary setValid calls
    const prevValidRef = useRef<boolean>();

    // Update validation state based on both pending changes AND required fields
    useEffect(() => {
        // Invalid if:
        // 1. There are pending changes that need to be committed, OR
        // 2. Required fields are not filled
        // Valid only if no pending changes AND all required fields are filled
        const isValid = !hasPendingChanges && hasRequiredFieldsFilled;

        // Only call setValid if the value actually changed
        if (prevValidRef.current !== isValid) {
            prevValidRef.current = isValid;
            setValid(isValid);
        }
    }, [hasPendingChanges, hasRequiredFieldsFilled, setValid]);

    return (
        <MetadataContainer
            entityType="asset"
            entityId={assetDetailState.assetId || "temp-asset-id"}
            databaseId={assetDetailState.databaseId}
            mode="offline"
            initialData={metadataArray}
            onDataChange={handleMetadataChange}
            onHasChangesChange={handleHasChangesChange}
            onValidationChange={handleValidationChange}
            restrictMetadataOutsideSchemas={
                assetDetailState.restrictMetadataOutsideSchemas || false
            }
        />
    );
};

export const AssetFileInfo = ({
    setFileUploadTableItems,
    setValid,
    showErrors,
    onCancel,
    onPrevious,
    onNext,
}: {
    setFileUploadTableItems: (fileUploadTableItems: FileUploadTableItem[]) => void;
    setValid: (v: boolean) => void;
    showErrors: boolean;
    /** The wizard's Cancel and Next, repeated in the action row above the file list. */
    onCancel?: () => void;
    onPrevious?: () => void;
    onNext?: () => void;
}) => {
    const [listView, setListView] = useState<ViewFilter>("all");
    const [forceOpenKey, setForceOpenKey] = useState(0);
    const assetDetailContext = useContext(AssetDetailContext) as AssetDetailContextType;
    const { assetDetailState, assetDetailDispatch } = assetDetailContext;
    const [previewFileError, setPreviewFileError] = useState<string | undefined>(undefined);
    const restriction = assetDetailState.restrictFileUploadsToExtensions;

    // The selection (what the user added) lives in the wizard state so it survives moving between
    // steps; the final paths are always derived from the whole selection (uploadPaths.ts).
    const roots = useMemo(() => assetDetailState.UploadRoots || [], [assetDetailState.UploadRoots]);
    const folderNameMode = assetDetailState.folderNameMode || "auto";
    const planned = useMemo(
        () =>
            planUploadPaths(roots, {
                flow: "createAsset",
                destination: "/",
                folderNameMode,
                restrictFileUploadsToExtensions: restriction,
            }),
        [roots, folderNameMode, restriction]
    );

    const applySelection = (nextRoots: UploadRoot[], nextMode: FolderNameMode) => {
        // The override only applies to a single folder; reset it once the selection changes shape.
        const mode = isSingleFolderSelection(nextRoots) ? nextMode : "auto";
        const items = plannedToUploadItems(
            planUploadPaths(nextRoots, {
                flow: "createAsset",
                destination: "/",
                folderNameMode: mode,
            })
        );
        assetDetailDispatch({
            type: "UPDATE_ASSET_UPLOAD_SELECTION",
            payload: { roots: nextRoots, folderNameMode: mode },
        });
        assetDetailDispatch({ type: "UPDATE_ASSET_FILES", payload: items });
        assetDetailDispatch({
            type: "UPDATE_ASSET_IS_MULTI_FILE",
            payload: items.length > 1 || nextRoots.some((r) => r.kind === "folder"),
        });
        setFileUploadTableItems(items);
    };

    // Check for preview files in the selected files
    const hasPreviewFiles = useMemo(() => {
        if (!assetDetailState.Asset) return false;
        return assetDetailState.Asset.some((item) => item.name.includes(PREVIEW_FILE_PATTERN));
    }, [assetDetailState.Asset]);

    const pathErrorReason = blockingReason(planned);

    // Every row error blocks the step: duplicate and invalid paths, and files the database's
    // extension restriction refuses (the planner applies the same rule as validateFiles).
    useEffect(() => {
        setValid(!pathErrorReason);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [pathErrorReason]);

    // Function to handle preview file selection with size and extension validation
    const handlePreviewFileSelection = (file: File | null) => {
        if (file && file.size > MAX_PREVIEW_FILE_SIZE) {
            setPreviewFileError(
                "Preview file exceeds maximum allowed size of 5 MiB (5,242,880 bytes)"
            );
            // Don't update the state with the oversized file
            return;
        }

        if (file && !isPreviewExtensionAllowed(file.name)) {
            setPreviewFileError(
                `Extension ${getPreviewFileExtension(
                    file.name
                )} is not allowed. Preview files must be one of: ${previewFileFormatsStr}`
            );
            // Don't update the state with the unsupported file
            return;
        }

        // Clear any previous error
        setPreviewFileError(undefined);

        // Update the state with the valid file
        assetDetailDispatch({
            type: "UPDATE_ASSET_PREVIEW",
            payload: file,
        });
    };

    const planBytes = planned.reduce((n, p) => n + p.size, 0);
    const restrictionExtensions = parseAllowedExtensions(
        assetDetailState.restrictFileUploadsToExtensions
    );
    const callouts: UploadCallout[] = [];
    if (restrictionExtensions !== null) {
        callouts.push({
            id: "restrictions",
            kind: "warning",
            title: "File upload restrictions",
            body: (
                <>
                    This {Synonyms.database} only allows files with these extensions:{" "}
                    <strong>{assetDetailState.restrictFileUploadsToExtensions}</strong>. Preview
                    files (containing {PREVIEW_FILE_PATTERN} in the filename) are exempt, but must
                    be one of {previewFileFormatsStr}.
                </>
            ),
        });
    }
    if (pathErrorReason) {
        callouts.push({
            id: "blocking",
            kind: "error",
            body: pathErrorReason,
            action: {
                label: UPLOAD_FORM_COPY.showErrors,
                onClick: () => {
                    setListView("errors");
                    setForceOpenKey((k) => k + 1);
                },
            },
        });
    }
    for (const note of selectionNotes("createAsset", roots)) {
        callouts.push({ id: note.id, kind: "info", body: note.text });
    }

    return (
        <FileSelectionLayout
            help={UPLOAD_FORM_COPY.stepHelp}
            actionBar={
                onCancel && onNext ? (
                    <UploadActionBar
                        summary={selectionSummary(planned.length, formatBytes(planBytes))}
                        onCancel={onCancel}
                        onPrevious={onPrevious}
                        primaryLabel={UPLOAD_FORM_COPY.next}
                        onPrimary={onNext}
                        primaryDisabled={!!pathErrorReason}
                        blockedReason={pathErrorReason}
                    />
                ) : null
            }
            callouts={<UploadCallouts items={callouts} />}
            picker={
                <DragDropFileUpload
                    label={`${Synonyms.Asset} Files`}
                    description={
                        planned.length > 0
                            ? `Total Files to Upload: ${planned.length}`
                            : "Add files, a folder, or drop several at once (optional). A single folder added on its own becomes the asset's contents."
                    }
                    onAdd={(added) => applySelection([...roots, ...added], folderNameMode)}
                />
            }
            howAdded={
                <>
                    <CompletionModeChoice />
                    <FolderModeChoice
                        flow="createAsset"
                        destination="/"
                        roots={roots}
                        folderNameMode={folderNameMode}
                        onFolderNameModeChange={(mode) => applySelection(roots, mode)}
                    />
                </>
            }
            list={{
                count: planned.length,
                summary: selectionSummary(planned.length, formatBytes(planBytes)),
                forceOpenKey,
                node: (
                    <UploadPreview
                        flow="createAsset"
                        destination="/"
                        roots={roots}
                        planned={planned}
                        folderNameMode={folderNameMode}
                        onFolderNameModeChange={(mode) => applySelection(roots, mode)}
                        onRemove={(ids) =>
                            applySelection(removeFromRoots(roots, ids), folderNameMode)
                        }
                        onRemoveAll={() => applySelection([], "auto")}
                        listOnly
                        view={listView}
                        onViewChange={setListView}
                    />
                ),
            }}
            moreOptions={{
                summary: assetDetailState.Preview
                    ? `Preview image: ${assetDetailState.Preview.name}`
                    : UPLOAD_FORM_COPY.moreOptionsSummary,
                node: (
                    <div className="flex flex-col gap-4">
                        <FileUpload
                            label={`${Synonyms.Asset} Overall Preview File (Optional)`}
                            disabled={false}
                            setFile={handlePreviewFileSelection}
                            fileFormats={previewFileFormatsStr}
                            file={assetDetailState.Preview || undefined}
                            errorText={previewFileError}
                            description={`File types: ${previewFileFormatsStr}. Maximum allowed size: 5 MiB.`}
                            data-testid="preview-file"
                        />
                        <PreviewFileGuidance hasPreviewFiles={hasPreviewFiles} />
                    </div>
                ),
            }}
        />
    );
};

/** What preview files are and which rules they follow; the text the info alert of this step used to carry. */
export const PreviewFileGuidance = ({ hasPreviewFiles }: { hasPreviewFiles: boolean }) => (
    <div className="text-sm text-text-primary" data-testid="preview-file-guidance">
        <p className="m-0 mb-2">
            Files with <strong>{PREVIEW_FILE_PATTERN}</strong> in the filename will be ingested as
            preview files for their associated files. For example,{" "}
            <code>model.gltf{PREVIEW_FILE_PATTERN}png</code> will be used as a preview for{" "}
            <code>model.gltf</code>.
        </p>
        <ul className="m-0 pl-5">
            <li>
                You cannot upload a preview file for a file that is not part of this upload or is
                already uploaded as part of the {Synonyms.asset}.
            </li>
            <li>
                Only{" "}
                {previewFileFormats.map((ext, index) => (
                    <React.Fragment key={ext}>
                        {index > 0 && ", "}
                        <code>{ext}</code>
                    </React.Fragment>
                ))}{" "}
                are valid file extensions for preview files.
            </li>
            <li>Preview files must be 5 MiB (5,242,880 bytes) or less in size.</li>
            <li>
                An image in one of these formats under 5 MiB is shown as its own preview, so it
                needs no preview file. TGA, TIFF, larger images and video get a generated preview
                when media previews are enabled.
            </li>
        </ul>
        {hasPreviewFiles && (
            <p className="m-0 mt-2">
                <strong>Note:</strong> Some of your selected files will be treated as preview files
                based on their filenames.
            </p>
        )}
    </div>
);

const AssetUploadReview = ({
    metadata,
    setActiveStepIndex,
    actionBar,
}: {
    metadata: Metadata;
    setActiveStepIndex: (step: number) => void;
    /** The action row of the step: Cancel, Previous and Create and Upload, like the steps before it. */
    actionBar?: React.ReactNode;
}) => {
    const assetDetailContext = useContext(AssetDetailContext) as AssetDetailContextType;
    const { assetDetailState } = assetDetailContext;
    const { can: canCallRoute, loading: routesLoading } = useAllowedRoutes({
        databaseId: assetDetailState?.databaseId,
    });
    const canReadSchemas = canCallRoute("GET", COMPLIANCE_SCHEMAS_API_ROUTE);
    const [schema, setSchema] = useState<ReviewComplianceSchema | null>(null);
    // True from opening the step until the schema read has answered (or turned out not to apply),
    // so the details block reserves the schema row instead of growing when it arrives.
    const [schemaSettled, setSchemaSettled] = useState(false);

    // The schema in force: the one chosen for this asset, else the database's. Read through the
    // existing listing only to show what it requires; the review never decides anything from it.
    const schemaName =
        assetDetailState.complianceSchemaName ||
        assetDetailState.databaseInfo?.complianceSchemaName;
    useEffect(() => {
        setSchema(null);
        setSchemaSettled(false);
        if (routesLoading) return;
        if (!canReadSchemas || !schemaName || !assetDetailState.databaseId) {
            setSchemaSettled(true);
            return;
        }
        let cancelled = false;
        fetchComplianceSchemas(assetDetailState.databaseId).then(([ok, result]) => {
            if (cancelled) return;
            setSchemaSettled(true);
            if (!ok || !Array.isArray(result)) return;
            const found = result.find((s) => s.schemaName === schemaName);
            const rules = (found?.schemaBody as any)?.rules;
            if (!found) return;
            setSchema({
                name: found.schemaName,
                description: found.description,
                rules:
                    rules && typeof rules === "object"
                        ? Object.entries(rules).map(([name, rule]: [string, any]) => ({
                              name,
                              ruleType: String(rule?.ruleType ?? ""),
                              enforcement: String(rule?.enforcement ?? ""),
                          }))
                        : [],
            });
        });
        return () => {
            cancelled = true;
        };
    }, [canReadSchemas, routesLoading, schemaName, assetDetailState.databaseId]);

    // Create a preview file item if it exists
    const previewFileItem = assetDetailState.Preview
        ? ({
              handle: { getFile: () => Promise.resolve(assetDetailState.Preview as File) },
              index: 99999, // Use a high index to distinguish from regular files
              name: assetDetailState.Preview.name,
              size: assetDetailState.Preview.size,
              relativePath: `previews/${assetDetailState.Preview.name}`,
              progress: 0,
              status: "Queued" as "Queued" | "In Progress" | "Completed" | "Failed", // Explicitly type the status
              loaded: 0,
              total: assetDetailState.Preview.size,
          } as FileUploadTableItem)
        : null;

    // Combine asset files and preview file for display
    const allFiles = [
        ...(assetDetailState.Asset || []),
        ...(previewFileItem ? [previewFileItem] : []),
    ];

    const model = useMemo(
        () =>
            buildReviewModel({
                assetDetail: assetDetailState,
                metadata,
                sessionsEnabled: uploadSessionsEnabled(),
                completionMode: readCompletionMode(),
                schema,
                schemaLoading: !schemaSettled && !!schemaName,
            }),
        [assetDetailState, metadata, schema, schemaSettled, schemaName]
    );

    const typeOf = (item: FileUploadTableItem) =>
        item.index === 99999 || item.name.includes(PREVIEW_FILE_PATTERN)
            ? "Preview File"
            : `${Synonyms.Asset} File`;

    return (
        <UploadReview
            model={model}
            actionBar={actionBar}
            onEdit={(step) =>
                setActiveStepIndex(
                    { details: 0, metadata: 1, links: 2, files: FILE_STEP_INDEX }[step]
                )
            }
            fileList={
                <FileUploadTable
                    allItems={allFiles}
                    resume={false}
                    showCount={false}
                    columnDefinitions={[
                        {
                            id: "type",
                            header: "Type",
                            cell: typeOf,
                            sortingField: "type",
                            sortingComparator: (a: FileUploadTableItem, b: FileUploadTableItem) =>
                                typeOf(a).localeCompare(typeOf(b)),
                            isRowHeader: false,
                        },
                        {
                            id: "filepath",
                            header: "Path",
                            cell: (item: FileUploadTableItem) => item.relativePath,
                            sortingField: "relativePath",
                            sortingComparator: (a: FileUploadTableItem, b: FileUploadTableItem) =>
                                a.relativePath.localeCompare(b.relativePath),
                            isRowHeader: true,
                        },
                        {
                            id: "filesize",
                            header: "Size",
                            cell: (item: FileUploadTableItem) =>
                                item.total ? shortenBytes(item.total) : "0b",
                            sortingField: "total",
                            sortingComparator: (a: FileUploadTableItem, b: FileUploadTableItem) =>
                                a.total - b.total,
                            isRowHeader: false,
                        },
                    ]}
                />
            }
        />
    );
};

const UploadForm = () => {
    const assetDetailContext = useContext(AssetDetailContext) as AssetDetailContextType;
    const { assetDetailState, assetDetailDispatch } = assetDetailContext;
    const [activeStepIndex, setActiveStepIndex] = useState(0);
    const [metadata, setMetadata] = useState<Metadata>({});
    const [fileUploadTableItems, setFileUploadTableItems] = useState<FileUploadTableItem[]>([]);
    const [freezeWizardButtons, setFreezeWizardButtons] = useState(false);
    const [showUploadAndExecProgress, setShowUploadAndExecProgress] = useState(false);
    // Why the compliance schema chosen for the new asset was not bound after the upload, or null.
    const [complianceBindWarning, setComplianceBindWarning] = useState<string | null>(null);
    const [uploadExecutionProps, setUploadExecutionProps] = useState<UploadExecutionProps>();
    const [previewUploadProgress, setPreviewUploadProgress] = useState<ProgressBarProps>({
        value: 0,
        status: "in-progress",
    });
    const [isCancelVisible, setCancelVisible] = useState(false);
    const [showErrorsForPage, setShowErrorsForPage] = useState(-1);
    // One entry per wizard step. Sized to the step count: the setters below write indices 0-3, so a
    // 3-element initial value left index 3 `undefined` until that step first reported.
    const [validSteps, setValidSteps] = useState([false, false, false, false, false]);

    useEffect(() => {
        if (assetDetailState.assetId && fileUploadTableItems.length > 0) {
            assetDetailDispatch({ type: "UPDATE_ASSET_FILES", payload: fileUploadTableItems });
        }
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [fileUploadTableItems]);

    const [execStatus, setExecStatus] = useState<Record<string, StatusIndicatorProps.Type>>({});

    const getUpdatedItemAfterProgress = (
        item: FileUploadTableItem,
        loaded: number,
        total: number
    ): FileUploadTableItem => {
        const progress = Math.round((loaded / total) * 100);
        const status = item.status;
        if (loaded === total) {
            return {
                ...item,
                loaded: loaded,
                total: total,
                progress: progress,
                status: "Completed",
            };
        }
        if (status === "Queued") {
            return {
                ...item,
                loaded: loaded,
                total: total,
                progress: progress,
                status: "In Progress",
                startedAt: Math.floor(new Date().getTime() / 1000),
            };
        } else {
            return {
                ...item,
                loaded: loaded,
                total: total,
                status: "In Progress",
                progress: progress,
            };
        }
    };
    const updateProgressForFileUploadItem = (index: number, loaded: number, total: number) => {
        setFileUploadTableItems((prevState) => {
            return prevState.map((item) =>
                item.index === index ? getUpdatedItemAfterProgress(item, loaded, total) : item
            );
        });
    };

    const fileUploadComplete = (index: number, event: any) => {
        setFileUploadTableItems((prevState) => {
            return prevState.map((item) =>
                item.index === index ? { ...item, status: "Completed", progress: 100 } : item
            );
        });
    };

    const fileUploadError = (index: number, event: any) => {
        setFileUploadTableItems((prevState) => {
            return prevState.map((item) =>
                item.index === index ? { ...item, status: "Failed" } : item
            );
        });
    };
    const moveToQueued = (index: number) => {
        setFileUploadTableItems((prevState) => {
            return prevState.map((item) =>
                item.index === index ? { ...item, status: "Queued" } : item
            );
        });
    };

    // Moving to another step: leaving a step forward needs it to be valid (its errors then show);
    // going back is always allowed. The wizard's own Next, Previous and Skip, and the action row
    // below, all come through here.
    const goToStep = (requestedStepIndex: number) => {
        setShowErrorsForPage(activeStepIndex);
        if (validSteps[activeStepIndex] || activeStepIndex > requestedStepIndex) {
            setActiveStepIndex(requestedStepIndex);
        }
    };

    const stepTitles = [
        `${Synonyms.Asset} Details`,
        `${Synonyms.Asset} Metadata`,
        `${Synonyms.Asset} Relationships`,
        UPLOAD_FORM_COPY.selectFilesStep,
        "Review and Upload",
    ];

    /**
     * The action row at the top of a step before the file step: the same row as the file step's, with
     * Previous (not on the first step) and, where the wizard offers it, the skip action.
     */
    const stepActionBar = (stepIndex: number) => {
        const skipTarget = wizardSkipTarget(stepIndex);
        return (
            <Box padding={{ bottom: "m" }}>
                <UploadActionBar
                    summary={`Step ${stepIndex + 1} of ${stepTitles.length}`}
                    onCancel={() => setCancelVisible(true)}
                    onPrevious={stepIndex > 0 ? () => goToStep(stepIndex - 1) : undefined}
                    skipLabel={skipTarget >= 0 ? `Skip to ${stepTitles[skipTarget]}` : undefined}
                    onSkip={skipTarget >= 0 ? () => goToStep(skipTarget) : undefined}
                    primaryLabel={UPLOAD_FORM_COPY.next}
                    onPrimary={() => goToStep(stepIndex + 1)}
                />
            </Box>
        );
    };

    /**
     * Submits the wizard: the one path for the footer's own submit and the Create and Upload button in the
     * action row at the top of the review step (#1528, owner UAT 2026-12-31). Same validation, same request.
     */
    const submitWizard = (submitEvent: NonCancelableCustomEvent<{}>) => {
        // A non-optional step that was SKIPPED PAST must still block the upload.
        //
        // `allowSkipTo` is deliberately kept (a Playwright spec and other flows rely on
        // it), and `onNavigate` above can only validate the step being left -- so from a
        // valid step 0, "Skip to Select Files to Upload" jumps over the metadata step
        // even though it is declared `isOptional: false`. Gating navigation cannot close
        // that; gating SUBMIT can, which is the shape chosen for it.
        //
        // Indices are the `isOptional: false` steps in the `steps` array below —
        // 0 (Asset Details) and 1 (Asset Metadata). Kept as an explicit list rather than
        // derived, because `steps` is defined inline further down and is not in scope here.
        const firstInvalid = firstIncompleteRequiredStep(validSteps);
        if (firstInvalid !== undefined) {
            // Send the user to the offending step with its errors shown, rather than
            // failing the upload at the API and reporting it as a server rejection.
            setShowErrorsForPage(firstInvalid);
            setActiveStepIndex(firstInvalid);
            return;
        }
        return onSubmit({
            assetDetail: assetDetailState,
            setFreezeWizardButtons,
            metadata,
            execStatus,
            setExecStatus,
            setShowUploadAndExecProgress,
            moveToQueued,
            updateProgressForFileUploadItem,
            fileUploadComplete,
            fileUploadError,
            setPreviewUploadProgress,
            setUploadExecutionProps,
        })(submitEvent);
    };

    return (
        <Box padding={{ left: "l", right: "l" }}>
            {isCancelVisible && (
                <CancelButtonModal onDismiss={setCancelVisible} visible={isCancelVisible} />
            )}
            {showUploadAndExecProgress && (
                <>
                    <AssetUploadWorkflow
                        assetDetail={assetDetailState}
                        metadata={metadata}
                        fileItems={fileUploadTableItems}
                        onComplete={async (response) => {
                            console.log("Upload completed:", response);
                            setComplianceBindWarning(
                                await bindComplianceSchemaAfterCreate(
                                    assetDetailState,
                                    response.assetId
                                )
                            );
                            // Remove window beforeunload handler
                            window.onbeforeunload = null;
                        }}
                        onCancel={() => {
                            setShowUploadAndExecProgress(false);
                            setFreezeWizardButtons(false);
                            // Remove window beforeunload handler
                            window.onbeforeunload = null;
                        }}
                    />
                    {complianceBindWarning && (
                        <Alert type="warning" header="Compliance schema not bound">
                            {complianceBindWarning}
                        </Alert>
                    )}
                </>
            )}
            {!showUploadAndExecProgress && (
                <Wizard
                    i18nStrings={{
                        stepNumberLabel: (stepNumber) => `Step ${stepNumber}`,
                        collapsedStepsLabel: (stepNumber, stepsCount) =>
                            `Step ${stepNumber} of ${stepsCount}`,
                        skipToButtonLabel: (step, stepNumber) => `Skip to ${step.title}`,
                        navigationAriaLabel: "Steps",
                        cancelButton: "Cancel",
                        previousButton: "Previous",
                        nextButton: "Next",
                        submitButton: UPLOAD_FORM_COPY.createAndUpload,
                        optional: "optional",
                    }}
                    isLoadingNextStep={freezeWizardButtons}
                    // Every step before the review has its own action row at the top, so the wizard
                    // footer is empty there: one set of controls, not two.
                    customPrimaryActions={wizardFooterActions(activeStepIndex)}
                    onCancel={(event) => {
                        setCancelVisible(true);
                    }}
                    onNavigate={({ detail }) => goToStep(detail.requestedStepIndex)}
                    activeStepIndex={activeStepIndex}
                    onSubmit={submitWizard}
                    allowSkipTo
                    steps={[
                        {
                            title: `${Synonyms.Asset} Details`,
                            isOptional: false,
                            content: (
                                <>
                                    {stepActionBar(0)}
                                    <AssetPrimaryInfo
                                        setValid={(v: boolean) => {
                                            const newValidSteps = [...validSteps];
                                            newValidSteps[0] = v;
                                            setValidSteps(newValidSteps);
                                        }}
                                        showErrors={showErrorsForPage >= 0}
                                    />
                                </>
                            ),
                        },
                        {
                            title: `${Synonyms.Asset} Metadata`,
                            content: (
                                <>
                                    {stepActionBar(1)}
                                    <AssetMetadataInfo
                                        setValid={(v: boolean) => {
                                            const newValidSteps = [...validSteps];
                                            newValidSteps[1] = v;
                                            setValidSteps(newValidSteps);
                                        }}
                                        showErrors={showErrorsForPage >= 1}
                                        metadata={metadata}
                                        setMetadata={setMetadata}
                                    />
                                </>
                            ),
                            isOptional: false,
                        },
                        {
                            title: `${Synonyms.Asset} Relationships`,
                            content: (
                                <>
                                    {stepActionBar(2)}
                                    <AssetLinkingInfo
                                        setValid={(v: boolean) => {
                                            const newValidSteps = [...validSteps];
                                            newValidSteps[2] = v;
                                            setValidSteps(newValidSteps);
                                        }}
                                        showErrors={showErrorsForPage >= 2}
                                    />
                                </>
                            ),
                            isOptional: true,
                        },
                        {
                            title: UPLOAD_FORM_COPY.selectFilesStep,
                            content: (
                                <AssetFileInfo
                                    setFileUploadTableItems={setFileUploadTableItems}
                                    setValid={(v: boolean) => {
                                        const newValidSteps = [...validSteps];
                                        newValidSteps[3] = v;
                                        setValidSteps(newValidSteps);
                                    }}
                                    showErrors={showErrorsForPage >= 3}
                                    onCancel={() => setCancelVisible(true)}
                                    onPrevious={() => setActiveStepIndex(FILE_STEP_INDEX - 1)}
                                    onNext={() => {
                                        setShowErrorsForPage(FILE_STEP_INDEX);
                                        if (validSteps[FILE_STEP_INDEX] !== false)
                                            setActiveStepIndex(FILE_STEP_INDEX + 1);
                                    }}
                                />
                            ),
                            isOptional: true,
                        },
                        {
                            title: "Review and Upload",
                            content: (
                                <AssetUploadReview
                                    metadata={metadata}
                                    setActiveStepIndex={setActiveStepIndex}
                                    actionBar={
                                        <Box padding={{ bottom: "m" }}>
                                            <UploadActionBar
                                                summary={`Step ${REVIEW_STEP_INDEX + 1} of ${
                                                    stepTitles.length
                                                }`}
                                                onCancel={() => setCancelVisible(true)}
                                                onPrevious={() => goToStep(REVIEW_STEP_INDEX - 1)}
                                                primaryLabel={UPLOAD_FORM_COPY.createAndUpload}
                                                onPrimary={() =>
                                                    void submitWizard({
                                                        detail: {},
                                                    } as NonCancelableCustomEvent<{}>)
                                                }
                                                primaryDisabled={freezeWizardButtons}
                                            />
                                        </Box>
                                    }
                                />
                            ),
                        },
                    ]}
                />
            )}
        </Box>
    );
};

export default function AssetUploadPage() {
    usePageTitle(`Create ${Synonyms.Asset}`);
    const [state, dispatch] = useReducer(assetDetailReducer, {
        isMultiFile: false,
        isDistributable: true,
    });
    return (
        <AssetDetailContext.Provider
            value={{ assetDetailState: state, assetDetailDispatch: dispatch }}
        >
            <Box padding={{ top: false ? "s" : "m", horizontal: "l" }}>
                <Grid gridDefinition={[{ colspan: { default: 12 } }]}>
                    <div>
                        <TextContent>
                            <Header variant="h1">Create and Upload {Synonyms.Asset}</Header>
                        </TextContent>
                        <UploadForm />
                    </div>
                </Grid>
                <div style={{ paddingBottom: "20px" }} />
            </Box>
        </AssetDetailContext.Provider>
    );
}
