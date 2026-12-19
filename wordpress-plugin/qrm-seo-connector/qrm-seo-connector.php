<?php
/**
 * Plugin Name:       QRM SEO Connector
 * Description:       Lets the QRM SEO Platform read and write the SEO title, meta description, canonical URL and robots settings of Yoast SEO and Rank Math, and approved text in Elementor heading, text editor and icon list widgets (through Elementor's own Document::save), via permission-protected REST endpoints.
 * Version:           1.1.0
 * Requires at least: 5.6
 * Requires PHP:      7.4
 * License:           MIT
 * Text Domain:       qrm-seo-connector
 *
 * Security: every route requires an authenticated user (e.g. an Application Password). Reading or writing a post's SEO fields
 * requires current_user_can( 'edit_post', $id ) for that post. Values are sanitised; nothing else on the site is changed.
 */

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

const QRM_SEO_CONNECTOR_VERSION = '1.1.0';
const QRM_SEO_NS                = 'qrm-seo/v1';

/** The active SEO plugin this connector can handle: yoast | rankmath | none. */
function qrm_seo_plugin() {
	if ( defined( 'WPSEO_VERSION' ) ) {
		return 'yoast';
	}
	if ( defined( 'RANK_MATH_VERSION' ) || class_exists( 'RankMath' ) ) {
		return 'rankmath';
	}
	return 'none';
}

function qrm_seo_writable() {
	return 'none' === qrm_seo_plugin() ? array() : array( 'title', 'description', 'canonical', 'robots' );
}

function qrm_seo_read( $post_id ) {
	$post_id = (int) $post_id;
	$plugin  = qrm_seo_plugin();
	$out     = array(
		'id'          => $post_id,
		'plugin'      => $plugin,
		'title'       => null,
		'description' => null,
		'canonical'   => null,
		'robots'      => null,
	);
	if ( 'yoast' === $plugin ) {
		$out['title']       = (string) get_post_meta( $post_id, '_yoast_wpseo_title', true );
		$out['description'] = (string) get_post_meta( $post_id, '_yoast_wpseo_metadesc', true );
		$out['canonical']   = (string) get_post_meta( $post_id, '_yoast_wpseo_canonical', true );
		$noindex            = (string) get_post_meta( $post_id, '_yoast_wpseo_meta-robots-noindex', true ); // '1' noindex, '2' index, '' default.
		$nofollow           = (string) get_post_meta( $post_id, '_yoast_wpseo_meta-robots-nofollow', true ); // '1' nofollow.
		$out['robots']      = array(
			'noindex'  => '1' === $noindex,
			'nofollow' => '1' === $nofollow,
		);
	} elseif ( 'rankmath' === $plugin ) {
		$out['title']       = (string) get_post_meta( $post_id, 'rank_math_title', true );
		$out['description'] = (string) get_post_meta( $post_id, 'rank_math_description', true );
		$out['canonical']   = (string) get_post_meta( $post_id, 'rank_math_canonical_url', true );
		$robots             = get_post_meta( $post_id, 'rank_math_robots', true );
		$robots             = is_array( $robots ) ? $robots : array();
		$out['robots']      = array(
			'noindex'  => in_array( 'noindex', $robots, true ),
			'nofollow' => in_array( 'nofollow', $robots, true ),
		);
	}
	return $out;
}

/** Set or clear (empty string) one meta value. */
function qrm_seo_set_meta( $post_id, $key, $value ) {
	if ( '' === $value ) {
		delete_post_meta( $post_id, $key );
	} else {
		update_post_meta( $post_id, $key, $value );
	}
}

function qrm_seo_write( $post_id, $params ) {
	$plugin = qrm_seo_plugin();
	if ( 'none' === $plugin ) {
		return new WP_Error( 'qrm_seo_no_plugin', 'No supported SEO plugin (Yoast SEO or Rank Math) is active.', array( 'status' => 409 ) );
	}
	$keys = 'yoast' === $plugin
		? array( 'title' => '_yoast_wpseo_title', 'description' => '_yoast_wpseo_metadesc', 'canonical' => '_yoast_wpseo_canonical' )
		: array( 'title' => 'rank_math_title', 'description' => 'rank_math_description', 'canonical' => 'rank_math_canonical_url' );

	foreach ( array( 'title', 'description' ) as $field ) {
		if ( array_key_exists( $field, $params ) ) {
			qrm_seo_set_meta( $post_id, $keys[ $field ], sanitize_text_field( (string) $params[ $field ] ) );
		}
	}
	if ( array_key_exists( 'canonical', $params ) ) {
		$url = trim( (string) $params['canonical'] );
		if ( '' !== $url && 0 !== strpos( $url, 'https://' ) && 0 !== strpos( $url, 'http://' ) ) {
			return new WP_Error( 'qrm_seo_bad_canonical', 'The canonical URL must be absolute.', array( 'status' => 400 ) );
		}
		qrm_seo_set_meta( $post_id, $keys['canonical'], '' === $url ? '' : esc_url_raw( $url ) );
	}
	if ( array_key_exists( 'robots', $params ) && is_array( $params['robots'] ) ) {
		$noindex  = ! empty( $params['robots']['noindex'] );
		$nofollow = ! empty( $params['robots']['nofollow'] );
		if ( 'yoast' === $plugin ) {
			qrm_seo_set_meta( $post_id, '_yoast_wpseo_meta-robots-noindex', $noindex ? '1' : '' );
			qrm_seo_set_meta( $post_id, '_yoast_wpseo_meta-robots-nofollow', $nofollow ? '1' : '' );
		} else {
			$robots = array( $noindex ? 'noindex' : 'index' );
			if ( $nofollow ) {
				$robots[] = 'nofollow';
			}
			update_post_meta( $post_id, 'rank_math_robots', $robots );
		}
	}
	clean_post_cache( $post_id );
	return qrm_seo_read( $post_id );
}

function qrm_seo_can_edit( WP_REST_Request $request ) {
	$id = (int) $request['id'];
	return $id > 0 && get_post( $id ) && current_user_can( 'edit_post', $id );
}

add_action(
	'rest_api_init',
	function () {
		register_rest_route(
			QRM_SEO_NS,
			'/status',
			array(
				'methods'             => 'GET',
				'permission_callback' => function () {
					return current_user_can( 'edit_posts' ) || current_user_can( 'edit_pages' );
				},
				'callback'            => function () {
					return array(
						'version'    => QRM_SEO_CONNECTOR_VERSION,
						'seo_plugin' => qrm_seo_plugin(),
						'writable'   => qrm_seo_writable(),
						'features'   => array( 'seo', 'elementor' ),
						'elementor'  => qrm_el_status(),
					);
				},
			)
		);

		// Batch read: /seo?type=page&ids=1,2,3 — items the user may not edit are left out.
		register_rest_route(
			QRM_SEO_NS,
			'/seo',
			array(
				'methods'             => 'GET',
				'permission_callback' => function () {
					return current_user_can( 'edit_posts' ) || current_user_can( 'edit_pages' );
				},
				'args'                => array(
					'ids' => array(
						'required'          => true,
						'sanitize_callback' => 'sanitize_text_field',
					),
				),
				'callback'            => function ( WP_REST_Request $request ) {
					$ids   = array_slice( array_filter( array_map( 'intval', explode( ',', (string) $request['ids'] ) ) ), 0, 100 );
					$items = array();
					foreach ( $ids as $id ) {
						if ( get_post( $id ) && current_user_can( 'edit_post', $id ) ) {
							$items[] = qrm_seo_read( $id );
						}
					}
					return array( 'items' => $items );
				},
			)
		);

		// Read or write one post's SEO fields: /seo/pages/123 or /seo/posts/123.
		register_rest_route(
			QRM_SEO_NS,
			'/seo/(?P<type>pages|posts)/(?P<id>\d+)',
			array(
				array(
					'methods'             => 'GET',
					'permission_callback' => 'qrm_seo_can_edit',
					'callback'            => function ( WP_REST_Request $request ) {
						return qrm_seo_read( (int) $request['id'] );
					},
				),
				array(
					'methods'             => 'POST',
					'permission_callback' => 'qrm_seo_can_edit',
					'callback'            => function ( WP_REST_Request $request ) {
						$params = $request->get_json_params();
						if ( ! is_array( $params ) ) {
							return new WP_Error( 'qrm_seo_bad_body', 'Send a JSON object.', array( 'status' => 400 ) );
						}
						return qrm_seo_write( (int) $request['id'], $params );
					},
				),
			)
		);
	}
);

require_once __DIR__ . '/includes/elementor.php';
