/*
 * Copyright 2022 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useRef, useState } from "react";

import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import ColumnLayout from "@cloudscape-design/components/column-layout";
import Container from "@cloudscape-design/components/container";
import Grid from "@cloudscape-design/components/grid";
import Header from "@cloudscape-design/components/header";
import Icon from "@cloudscape-design/components/icon";
import SpaceBetween from "@cloudscape-design/components/space-between";

import { ExternalLinkItem } from "../common/common-components";
import "../styles/landing-page.scss";
import { usePageTitle } from "../hooks/usePageTitle";

import addPipelinesImageSrc from "../resources/img/add_pipelines.png";
import buildWorkflowsImageSrc from "../resources/img/build_workflows.png";
import uploadAndManageImageSrc from "../resources/img/upload_and_manage.png";
import visualize3dVrImageSrc from "../resources/img/visualize_3d_vr.png";
import Synonyms from "../synonyms";

// One radio per slide. The radios are the carousel's keyboard controls: Tab reaches the
// selected one and the arrow keys change the slide, as in any radio group. The dot `label`s below
// the image are their pointer targets and show which slide is selected and focused.
const CarouselRadio = ({
    id,
    label,
    setSlide,
    slide,
}: {
    id: any;
    label: string;
    setSlide: any;
    slide: any;
}) => {
    return (
        <input
            type="radio"
            name="radio-buttons"
            id={id}
            aria-label={label}
            onChange={(evt) => setSlide(evt.target.id)}
            checked={slide === id}
        />
    );
};

const LandingPage = (props: any) => {
    const { navigationOpen } = props;
    usePageTitle("Home");
    const [carouselHeight, setCarouselHeight] = useState(400);
    const [slide, setSlide] = useState("img-1");
    const firstCarouselImageEl = useRef<HTMLImageElement>(null);

    // Measure the rendered height of the first carousel image and size the carousel
    // to match. The slides are absolutely positioned (zero intrinsic height), so the
    // carousel only becomes visible once this height is set.
    function measureCarouselHeight() {
        const currentHeight = firstCarouselImageEl?.current?.clientHeight;
        if (currentHeight && currentHeight !== carouselHeight) {
            setCarouselHeight(currentHeight);
        }
    }

    useEffect(() => {
        // Re-measure on navigation/resize. On a cold cache the image has no height yet
        // on first paint; the <img onLoad> handler below re-measures once it decodes.
        measureCarouselHeight();

        window.addEventListener("resize", measureCarouselHeight);
        return () => {
            window.removeEventListener("resize", measureCarouselHeight);
        };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [navigationOpen, carouselHeight]);

    // Handle the case where the image is already cached and complete before React
    // attaches the onLoad handler (the load event would not fire again).
    useEffect(() => {
        if (firstCarouselImageEl.current?.complete) {
            measureCarouselHeight();
        }
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    return (
        <Box margin={{ bottom: "l" }}>
            <div className="custom-home__header">
                <Box padding={{ vertical: "xxl", horizontal: "s" }}>
                    <Grid
                        gridDefinition={[
                            { offset: { l: 2, xxs: 1 }, colspan: { l: 8, xxs: 10 } },
                            {
                                colspan: { xl: 6, l: 5, s: 6, xxs: 10 },
                                offset: { l: 2, xxs: 1 },
                            },
                            {
                                colspan: { xl: 2, l: 3, s: 4, xxs: 10 },
                                offset: { s: 0, xxs: 1 },
                            },
                        ]}
                    >
                        <Box fontWeight="light" padding={{ top: "xs" }}>
                            <span className="custom-home__category">Visual Asset Management</span>
                        </Box>
                        <div className="custom-home__header-title">
                            <Box
                                variant="h1"
                                fontWeight="bold"
                                padding="n"
                                fontSize="display-l"
                                color="inherit"
                            >
                                Amazon VAMS
                            </Box>
                            <Box
                                fontWeight="light"
                                padding={{ bottom: "s" }}
                                fontSize="display-l"
                                color="inherit"
                            >
                                Management, distribution and automation for visual assets
                            </Box>
                            <Box variant="p" fontWeight="light">
                                <span className="custom-home__header-sub-title">
                                    Visual Asset Management with Amazon VAMS is a purpose built
                                    platform for storing and managing visual assets in the cloud,
                                    and a plugin system which allows for customize-able
                                    visualization, transformation, and delivery of these assets.
                                </span>
                            </Box>
                        </div>
                        {/* <Container>
                            <SpaceBetween size="xl">
                                <Box variant="h2" padding="n">
                                    Upload {Synonyms.Assets}
                                </Box>
                                <Box variant="p">
                                    Start uploading and managing your digital assets to get started.
                                </Box>
                                <Button href="#/upload" variant="primary">
                                    Upload {Synonyms.Assets}
                                </Button>
                            </SpaceBetween>
                        </Container> */}
                    </Grid>
                </Box>
            </div>

            <Box margin={{ top: "s" }} padding={{ top: "xxl", horizontal: "s" }}>
                <Grid
                    gridDefinition={[
                        {
                            colspan: { xl: 6, l: 5, s: 6, xxs: 10 },
                            offset: { l: 2, xxs: 1 },
                        },
                        {
                            colspan: { xl: 2, l: 3, s: 4, xxs: 10 },
                            offset: { s: 0, xxs: 1 },
                        },
                    ]}
                >
                    <div className="custom-home-main-content-area">
                        <SpaceBetween size="l">
                            <div>
                                <Box fontSize="heading-xl" fontWeight="normal" variant="h2">
                                    How it works
                                </Box>
                                <Container>
                                    <div className="carousel">
                                        {/* Not a list: three of this element's children are the
                                            carousel's own controls (the hidden radios and the dot
                                            strip), which the CSS needs as siblings of the slides,
                                            and a list whose children are not list items is
                                            announced wrongly by a screen reader. */}
                                        <div
                                            className="slides"
                                            role="radiogroup"
                                            aria-label="How it works"
                                            style={{ height: carouselHeight + "px" }}
                                        >
                                            <CarouselRadio
                                                id="img-1"
                                                label={`Upload & Manage ${Synonyms.Assets}`}
                                                setSlide={setSlide}
                                                slide={slide}
                                            />
                                            <div className="slide-container">
                                                <div className="slide-image">
                                                    <img
                                                        ref={firstCarouselImageEl}
                                                        src={uploadAndManageImageSrc}
                                                        alt={`Upload & Manage ${Synonyms.Assets}`}
                                                        onLoad={measureCarouselHeight}
                                                    />
                                                </div>
                                            </div>
                                            <CarouselRadio
                                                id="img-2"
                                                label="Visualize in 3d & VR"
                                                setSlide={setSlide}
                                                slide={slide}
                                            />
                                            <div className="slide-container">
                                                <div className="slide-image">
                                                    <img
                                                        src={visualize3dVrImageSrc}
                                                        alt="Visualize in 3d & VR"
                                                    />
                                                </div>
                                            </div>
                                            <CarouselRadio
                                                id="img-3"
                                                label="Add Pipelines"
                                                setSlide={setSlide}
                                                slide={slide}
                                            />

                                            <div className="slide-container">
                                                <div className="slide-image">
                                                    <img
                                                        src={addPipelinesImageSrc}
                                                        alt="Add Pipelines"
                                                    />
                                                </div>
                                            </div>
                                            <CarouselRadio
                                                id="img-4"
                                                label="Build Workflows"
                                                setSlide={setSlide}
                                                slide={slide}
                                            />

                                            <div className="slide-container">
                                                <div className="slide-image">
                                                    <img
                                                        src={buildWorkflowsImageSrc}
                                                        alt="Build Workflows"
                                                    />
                                                </div>
                                            </div>
                                            <div className="carousel-dots">
                                                <label
                                                    htmlFor="img-1"
                                                    className="carousel-dot"
                                                    id="img-dot-1"
                                                ></label>
                                                <label
                                                    htmlFor="img-2"
                                                    className="carousel-dot"
                                                    id="img-dot-2"
                                                ></label>
                                                <label
                                                    htmlFor="img-3"
                                                    className="carousel-dot"
                                                    id="img-dot-3"
                                                ></label>
                                                <label
                                                    htmlFor="img-4"
                                                    className="carousel-dot"
                                                    id="img-dot-4"
                                                ></label>
                                            </div>
                                        </div>
                                    </div>
                                </Container>
                            </div>

                            <div>
                                <Box fontSize="heading-xl" fontWeight="normal" variant="h2">
                                    Benefits and features
                                </Box>
                                <Container>
                                    <ColumnLayout columns={2} variant="text-grid">
                                        <div>
                                            <Box variant="h2" padding={{ top: "n" }}>
                                                Secure & Serverless
                                            </Box>
                                            <Box variant="p">
                                                A secure and serverless 3D Digital Assets Management
                                                and Distribution Service
                                            </Box>
                                        </div>
                                        <div>
                                            <Box variant="h2" padding={{ top: "n" }}>
                                                Simplified Solution
                                            </Box>
                                            <Box variant="p">
                                                Offers a simplified solution for organizations to
                                                ingest, store, revision control, convert, analyze,
                                                and distribute digital assets (3D models, images)
                                                globally
                                            </Box>
                                        </div>
                                        <div>
                                            <Box variant="h2" padding={{ top: "n" }}>
                                                Customize Asset Pipelines
                                            </Box>
                                            <Box variant="p">
                                                Allows customers to introduce and customize asset
                                                pipelines to suite their needs
                                            </Box>
                                        </div>
                                        <div>
                                            <Box variant="h2" padding={{ top: "n" }}>
                                                Single Source
                                            </Box>
                                            <Box variant="p">
                                                Enables cloud distribution of their digital assets,
                                                such as animations, images, user interfaces, even
                                                packaged XR tracking packages, all from a singular
                                                content delivery network stored on the customers
                                                account
                                            </Box>
                                        </div>
                                        <div>
                                            <Box variant="h2" padding={{ top: "n" }}>
                                                Industries
                                            </Box>
                                            <Box variant="p">
                                                Addresses the key challenges faced by entertainment,
                                                gaming, industrial augmented reality and digital
                                                twin customers
                                            </Box>
                                        </div>
                                        <div>
                                            <Box variant="h2" padding={{ top: "n" }}>
                                                Advanced Plugins
                                            </Box>
                                            <Box variant="p">
                                                Offers advanced plugins for viewing, transforming
                                                and analyzing digital assets
                                            </Box>
                                        </div>
                                    </ColumnLayout>
                                </Container>
                            </div>
                        </SpaceBetween>
                    </div>

                    <div className="custom-home__sidebar">
                        <SpaceBetween size="xxl">
                            <Container
                                header={
                                    <Header variant="h2">
                                        Getting started{" "}
                                        <span role="img" aria-label="Icon external Link">
                                            <Icon name="external" />
                                        </span>
                                    </Header>
                                }
                            >
                                <ul
                                    aria-label="Getting started documentation"
                                    className="custom-list-separator"
                                >
                                    <li>
                                        <ExternalLinkItem
                                            href="https://github.com/awslabs/visual-asset-management-system"
                                            text="VAMS on Github"
                                        />
                                    </li>
                                    <li>
                                        <ExternalLinkItem
                                            href="https://awslabs.github.io/visual-asset-management-system/"
                                            text="VAMS Documentation"
                                        />
                                    </li>
                                </ul>
                            </Container>

                            <Container
                                header={
                                    <Header variant="h2">
                                        More resources{" "}
                                        <span role="img" aria-label="Icon external Link">
                                            <Icon name="external" />
                                        </span>
                                    </Header>
                                }
                            ></Container>
                        </SpaceBetween>
                    </div>
                </Grid>
            </Box>
        </Box>
    );
};

export default LandingPage;
