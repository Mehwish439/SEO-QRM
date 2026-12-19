<?php
/**
 * QRM SEO Connector - Elementor text fields.
 *
 * Reads and changes ONE approved text setting of ONE Elementor widget, using Elementor's own Document API: the document is loaded
 * with Plugin::$instance->documents->get() and saved with Document::save( array( 'elements' => ... ) ), the same method Elementor's
 * editor uses (permission check, kses for users without unfiltered_html, _elementor_data, CSS/element caches, plain-text copy).
 * Post meta is never written directly.
 *
 * Supported settings (anything else is refused):
 *   heading      -> title                     (header_size is reported, never changed)
 *   text-editor  -> editor
 *   icon-list    -> icon_list.{item _id}.text
 *
 * Every write is refused when: the user cannot edit the post or the Elementor document; another user holds the edit lock; the
 * stored data changed since the caller read it (base_hash); the setting's current value is not the expected value; the element ID
 * is missing or not unique; the widget is a global widget; or the setting uses a dynamic tag.
 */

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

const QRM_EL_MIN_VERSION = '3.0.0';
const QRM_EL_FIELDS      = array(
	'heading'     => array( 'title' ),
	'text-editor' => array( 'editor' ),
	'icon-list'   => array( 'icon_list' ),
);

/** Elementor is loaded and recent enough. */
function qrm_el_status() {
	$active  = did_action( 'elementor/loaded' ) && class_exists( '\Elementor\Plugin' ) && defined( 'ELEMENTOR_VERSION' );
	$version = $active ? ELEMENTOR_VERSION : null;
	return array(
		'active'    => (bool) $active,
		'version'   => $version,
		'supported' => $active && version_compare( $version, QRM_EL_MIN_VERSION, '>=' ),
		'widgets'   => array_keys( QRM_EL_FIELDS ),
	);
}

/** The ID of another user holding the edit lock on the post, or false. */
function qrm_el_lock( $post_id ) {
	if ( ! function_exists( 'wp_check_post_lock' ) ) {
		require_once ABSPATH . 'wp-admin/includes/post.php';
	}
	return wp_check_post_lock( $post_id );
}

/** The raw stored JSON string (what the backup keeps) and its SHA-256. */
function qrm_el_raw( $post_id ) {
	wp_cache_delete( $post_id, 'post_meta' );
	$raw = get_post_meta( $post_id, '_elementor_data', true );
	$raw = is_string( $raw ) ? $raw : wp_json_encode( $raw );
	return array( $raw, hash( 'sha256', (string) $raw ) );
}

/** The Elementor document, or a WP_Error explaining why it cannot be used. */
function qrm_el_document( $post_id ) {
	$st = qrm_el_status();
	if ( ! $st['active'] ) {
		return new WP_Error( 'qrm_el_inactive', 'Elementor is not active on this site.', array( 'status' => 409 ) );
	}
	if ( ! $st['supported'] ) {
		return new WP_Error( 'qrm_el_old', 'Elementor ' . $st['version'] . ' is older than ' . QRM_EL_MIN_VERSION . '.', array( 'status' => 409 ) );
	}
	$document = \Elementor\Plugin::$instance->documents->get( (int) $post_id, false );
	if ( ! $document ) {
		return new WP_Error( 'qrm_el_no_document', 'Elementor has no document for this post.', array( 'status' => 404 ) );
	}
	if ( ! $document->is_built_with_elementor() ) {
		return new WP_Error( 'qrm_el_not_built', 'This post is not built with Elementor.', array( 'status' => 409 ) );
	}
	if ( ! $document->is_editable_by_current_user() ) {
		return new WP_Error( 'qrm_el_forbidden', 'This user may not edit this page in Elementor.', array( 'status' => 403 ) );
	}
	return $document;
}

/** Defaults of the widget's text controls, so placeholder content (e.g. "List Item #1") can be recognised. */
function qrm_el_defaults( $widget ) {
	static $cache = array();
	if ( isset( $cache[ $widget ] ) ) {
		return $cache[ $widget ];
	}
	$out  = array();
	$type = \Elementor\Plugin::$instance->widgets_manager->get_widget_types( $widget );
	if ( $type ) {
		$controls = $type->get_controls();
		foreach ( QRM_EL_FIELDS[ $widget ] as $key ) {
			$default = isset( $controls[ $key ]['default'] ) ? $controls[ $key ]['default'] : null;
			if ( 'icon_list' === $key ) {
				$items = is_array( $default ) ? $default : array();
				$texts = array();
				foreach ( $items as $item ) {
					if ( isset( $item['text'] ) ) {
						$texts[] = (string) $item['text'];
					}
				}
				if ( isset( $controls[ $key ]['fields']['text']['default'] ) ) {
					$texts[] = (string) $controls[ $key ]['fields']['text']['default'];
				}
				$out[ $key ] = $texts;
			} elseif ( is_string( $default ) ) {
				$out[ $key ] = array( $default );
			}
		}
	}
	$cache[ $widget ] = $out;
	return $out;
}

function qrm_el_is_default( $widget, $key, $value ) {
	$defaults = qrm_el_defaults( $widget );
	$norm     = function ( $s ) {
		return trim( preg_replace( '/\s+/u', ' ', wp_strip_all_tags( (string) $s ) ) );
	};
	foreach ( isset( $defaults[ $key ] ) ? $defaults[ $key ] : array() as $d ) {
		if ( '' !== $norm( $d ) && $norm( $d ) === $norm( $value ) ) {
			return true;
		}
	}
	return false;
}

/** Walk the element tree; $fn( &$element ) may change the element by reference. */
function qrm_el_walk( array &$elements, callable $fn ) {
	foreach ( $elements as &$el ) {
		if ( ! is_array( $el ) ) {
			continue;
		}
		$fn( $el );
		if ( isset( $el['elements'] ) && is_array( $el['elements'] ) ) {
			qrm_el_walk( $el['elements'], $fn );
		}
	}
	unset( $el );
}

/** Image widgets and the URLs their attachment can be shown at, so an <img> on the page can be traced to its Media Library item. */
function qrm_el_image_info( array $settings ) {
	$img = isset( $settings['image'] ) && is_array( $settings['image'] ) ? $settings['image'] : array();
	$id  = isset( $img['id'] ) ? (int) $img['id'] : 0;
	$out = array(
		'attachment_id' => $id ?: null,
		'url'           => isset( $img['url'] ) ? (string) $img['url'] : '',
		'urls'          => array(),
		'placeholder'   => false !== strpos( isset( $img['url'] ) ? (string) $img['url'] : '', '/elementor/assets/images/placeholder' ),
	);
	if ( $id && get_post( $id ) ) {
		$out['urls'][] = wp_get_attachment_url( $id );
		$meta          = wp_get_attachment_metadata( $id );
		foreach ( ( isset( $meta['sizes'] ) && is_array( $meta['sizes'] ) ) ? $meta['sizes'] : array() as $size => $info ) {
			$src = wp_get_attachment_image_src( $id, $size );
			if ( $src ) {
				$out['urls'][] = $src[0];
			}
		}
		$out['urls'] = array_values( array_unique( array_filter( $out['urls'] ) ) );
	} elseif ( $id ) {
		$out['attachment_id'] = null; // the widget points to a deleted attachment
	}
	return $out;
}

/** Every supported text setting and every image widget of the page, flattened. */
function qrm_el_fields( array $elements ) {
	$counts = array();
	qrm_el_walk(
		$elements,
		function ( &$el ) use ( &$counts ) {
			if ( isset( $el['id'] ) ) {
				$counts[ $el['id'] ] = ( isset( $counts[ $el['id'] ] ) ? $counts[ $el['id'] ] : 0 ) + 1;
			}
		}
	);
	$fields = array();
	$images = array();
	qrm_el_walk(
		$elements,
		function ( &$el ) use ( &$fields, &$images, $counts ) {
			if ( ! isset( $el['elType'] ) || 'widget' !== $el['elType'] ) {
				return;
			}
			$widget   = isset( $el['widgetType'] ) ? (string) $el['widgetType'] : '';
			$settings = isset( $el['settings'] ) && is_array( $el['settings'] ) ? $el['settings'] : array();
			$dynamic  = isset( $settings['__dynamic__'] ) && is_array( $settings['__dynamic__'] ) ? $settings['__dynamic__'] : array();
			$unique   = isset( $el['id'] ) && 1 === $counts[ $el['id'] ];
			$base     = array(
				'element_id' => isset( $el['id'] ) ? (string) $el['id'] : '',
				'widget'     => $widget,
				'unique_id'  => $unique,
				'global'     => 'global' === $widget || ! empty( $el['templateID'] ),
			);
			if ( 'image' === $widget ) {
				$images[] = array_merge( $base, qrm_el_image_info( $settings ) );
				return;
			}
			if ( ! isset( QRM_EL_FIELDS[ $widget ] ) ) {
				return;
			}
			if ( 'heading' === $widget || 'text-editor' === $widget ) {
				$key = QRM_EL_FIELDS[ $widget ][0];
				if ( ! array_key_exists( $key, $settings ) && ! isset( $dynamic[ $key ] ) ) {
					$defaults           = qrm_el_defaults( $widget );
					$settings[ $key ]   = isset( $defaults[ $key ][0] ) ? $defaults[ $key ][0] : ''; // Elementor renders the default
				}
				$fields[] = array_merge(
					$base,
					array(
						'path'        => $key,
						'value'       => (string) ( isset( $settings[ $key ] ) ? $settings[ $key ] : '' ),
						'tag'         => 'heading' === $widget ? ( ! empty( $settings['header_size'] ) ? (string) $settings['header_size'] : 'h2' ) : null,
						'dynamic'     => isset( $dynamic[ $key ] ),
						'placeholder' => qrm_el_is_default( $widget, $key, isset( $settings[ $key ] ) ? $settings[ $key ] : '' ),
					)
				);
			} else { // icon-list repeater
				$items = isset( $settings['icon_list'] ) && is_array( $settings['icon_list'] ) ? $settings['icon_list'] : array();
				foreach ( $items as $item ) {
					if ( ! is_array( $item ) || empty( $item['_id'] ) ) {
						continue;
					}
					$item_dynamic = isset( $item['__dynamic__'] ) && is_array( $item['__dynamic__'] ) ? $item['__dynamic__'] : array();
					$fields[]     = array_merge(
						$base,
						array(
							'path'        => 'icon_list.' . $item['_id'] . '.text',
							'value'       => (string) ( isset( $item['text'] ) ? $item['text'] : '' ),
							'tag'         => null,
							'dynamic'     => isset( $item_dynamic['text'] ),
							'placeholder' => qrm_el_is_default( 'icon-list', 'icon_list', isset( $item['text'] ) ? $item['text'] : '' ),
						)
					);
				}
			}
		}
	);
	return array( $fields, $images );
}

/** Snapshot of the page for the platform: fields, images, hash and (on request) the complete stored data for backups. */
function qrm_el_read( $post_id, $include_raw = false ) {
	$document = qrm_el_document( $post_id );
	if ( is_wp_error( $document ) ) {
		return $document;
	}
	list( $raw, $hash ) = qrm_el_raw( $post_id );
	$elements            = json_decode( (string) $raw, true );
	if ( ! is_array( $elements ) ) {
		return new WP_Error( 'qrm_el_bad_data', 'The stored Elementor data is not valid JSON; nothing can be changed safely.', array( 'status' => 409 ) );
	}
	list( $fields, $images ) = qrm_el_fields( $elements );
	$lock                    = qrm_el_lock( $post_id );
	$post                    = get_post( $post_id );
	$out                     = array(
		'id'                => (int) $post_id,
		'elementor_version' => ELEMENTOR_VERSION,
		'hash'              => $hash,
		'modified_gmt'      => $post ? $post->post_modified_gmt : null,
		'locked_by_other'   => (bool) $lock,
		'fields'            => $fields,
		'images'            => $images,
	);
	if ( $include_raw ) {
		$settings            = get_post_meta( $post_id, '_elementor_page_settings', true );
		$out['raw']          = (string) $raw;
		$out['page_settings'] = is_array( $settings ) ? $settings : null;
		$out['edit_mode']    = get_post_meta( $post_id, '_elementor_edit_mode', true );
	}
	return $out;
}

/**
 * Change one setting in the element tree (by reference). Returns true, or a WP_Error that says why nothing was changed.
 */
function qrm_el_set( array &$elements, $element_id, $path, $expected, $value ) {
	$found  = 0;
	$result = new WP_Error( 'qrm_el_not_found', 'The widget ' . $element_id . ' was not found on this page.', array( 'status' => 409 ) );
	qrm_el_walk(
		$elements,
		function ( &$el ) use ( $element_id, $path, $expected, $value, &$found, &$result ) {
			if ( ! isset( $el['id'] ) || (string) $el['id'] !== (string) $element_id ) {
				return;
			}
			++$found;
			$widget = isset( $el['widgetType'] ) ? (string) $el['widgetType'] : '';
			if ( 'global' === $widget || ! empty( $el['templateID'] ) ) {
				$result = new WP_Error( 'qrm_el_global', 'This is a global widget: changing it would change every page that uses it.', array( 'status' => 409 ) );
				return;
			}
			if ( ! isset( QRM_EL_FIELDS[ $widget ] ) ) {
				$result = new WP_Error( 'qrm_el_widget', 'Widget type "' . $widget . '" is not supported.', array( 'status' => 409 ) );
				return;
			}
			$settings = isset( $el['settings'] ) && is_array( $el['settings'] ) ? $el['settings'] : array();
			$dynamic  = isset( $settings['__dynamic__'] ) && is_array( $settings['__dynamic__'] ) ? $settings['__dynamic__'] : array();
			if ( in_array( $path, array( 'title', 'editor' ), true ) ) {
				if ( ! in_array( $path, QRM_EL_FIELDS[ $widget ], true ) ) {
					$result = new WP_Error( 'qrm_el_path', 'Setting "' . $path . '" does not belong to a ' . $widget . ' widget.', array( 'status' => 400 ) );
					return;
				}
				if ( isset( $dynamic[ $path ] ) ) {
					$result = new WP_Error( 'qrm_el_dynamic', 'This setting uses dynamic content; change it in Elementor.', array( 'status' => 409 ) );
					return;
				}
				$current = array_key_exists( $path, $settings ) ? (string) $settings[ $path ] : null;
				if ( null === $current ) {
					$defaults = qrm_el_defaults( $widget );
					$current  = isset( $defaults[ $path ][0] ) ? $defaults[ $path ][0] : '';
				}
				if ( $current !== (string) $expected ) {
					$result = new WP_Error( 'qrm_el_changed', 'The current text of the widget is not the expected text; someone changed it.', array( 'status' => 409 ) );
					return;
				}
				$el['settings'][ $path ] = (string) $value;
				$result                  = true;
				return;
			}
			if ( preg_match( '/^icon_list\.([A-Za-z0-9_-]+)\.text$/', (string) $path, $m ) && 'icon-list' === $widget ) {
				$items = isset( $settings['icon_list'] ) && is_array( $settings['icon_list'] ) ? $settings['icon_list'] : array();
				$hits  = 0;
				foreach ( $items as $i => $item ) {
					if ( is_array( $item ) && isset( $item['_id'] ) && (string) $item['_id'] === $m[1] ) {
						++$hits;
						$idx = $i;
					}
				}
				if ( 1 !== $hits ) {
					$result = new WP_Error( 'qrm_el_item', 'The list item was not found exactly once.', array( 'status' => 409 ) );
					return;
				}
				if ( isset( $items[ $idx ]['__dynamic__']['text'] ) ) {
					$result = new WP_Error( 'qrm_el_dynamic', 'This list item uses dynamic content; change it in Elementor.', array( 'status' => 409 ) );
					return;
				}
				if ( (string) ( isset( $items[ $idx ]['text'] ) ? $items[ $idx ]['text'] : '' ) !== (string) $expected ) {
					$result = new WP_Error( 'qrm_el_changed', 'The current text of the list item is not the expected text; someone changed it.', array( 'status' => 409 ) );
					return;
				}
				$el['settings']['icon_list'][ $idx ]['text'] = (string) $value;
				$result                                      = true;
				return;
			}
			$result = new WP_Error( 'qrm_el_path', 'Unsupported setting path "' . $path . '".', array( 'status' => 400 ) );
		}
	);
	if ( $found > 1 ) {
		return new WP_Error( 'qrm_el_duplicate_id', 'The widget ID appears ' . $found . ' times on this page; it cannot be changed unambiguously.', array( 'status' => 409 ) );
	}
	return $result;
}

/** Save an element tree through Elementor's own Document::save(), then report what is stored now. */
function qrm_el_save( $post_id, $document, array $elements ) {
	$saved = $document->save( array( 'elements' => $elements ) );
	if ( ! $saved ) {
		return new WP_Error( 'qrm_el_save_failed', 'Elementor refused to save the document.', array( 'status' => 500 ) );
	}
	clean_post_cache( $post_id );
	return qrm_el_read( $post_id, true );
}

function qrm_el_guard( $post_id, $base_hash, $force = false ) {
	$document = qrm_el_document( $post_id );
	if ( is_wp_error( $document ) ) {
		return $document;
	}
	if ( qrm_el_lock( $post_id ) ) {
		return new WP_Error( 'qrm_el_locked', 'Another user is editing this page right now; try again when they have finished.', array( 'status' => 423 ) );
	}
	list( $raw, $hash ) = qrm_el_raw( $post_id );
	if ( ! $force && ( ! is_string( $base_hash ) || ! hash_equals( $hash, $base_hash ) ) ) {
		return new WP_Error( 'qrm_el_conflict', 'The page was changed in Elementor since it was read; read it again and review the change.', array( 'status' => 409, 'hash' => $hash ) );
	}
	return array( $document, $raw );
}

function qrm_el_patch( $post_id, array $p ) {
	foreach ( array( 'base_hash', 'element_id', 'path', 'expected', 'value' ) as $k ) {
		if ( ! array_key_exists( $k, $p ) || ! is_string( $p[ $k ] ) ) {
			return new WP_Error( 'qrm_el_bad_body', 'Missing or invalid "' . $k . '".', array( 'status' => 400 ) );
		}
	}
	$guard = qrm_el_guard( $post_id, $p['base_hash'] );
	if ( is_wp_error( $guard ) ) {
		return $guard;
	}
	list( $document, $raw ) = $guard;
	$elements               = json_decode( (string) $raw, true );
	if ( ! is_array( $elements ) ) {
		return new WP_Error( 'qrm_el_bad_data', 'The stored Elementor data is not valid JSON.', array( 'status' => 409 ) );
	}
	$ok = qrm_el_set( $elements, $p['element_id'], $p['path'], $p['expected'], $p['value'] );
	if ( is_wp_error( $ok ) ) {
		return $ok;
	}
	return qrm_el_save( $post_id, $document, $elements );
}

/** Put a complete backed-up element tree back (rollback of last resort), through the same Document::save(). */
function qrm_el_restore( $post_id, array $p ) {
	if ( ! isset( $p['raw'] ) || ! is_string( $p['raw'] ) ) {
		return new WP_Error( 'qrm_el_bad_body', 'Send the backed-up Elementor data as "raw".', array( 'status' => 400 ) );
	}
	$force = ! empty( $p['force'] );
	$guard = qrm_el_guard( $post_id, isset( $p['expected_hash'] ) ? $p['expected_hash'] : null, $force );
	if ( is_wp_error( $guard ) ) {
		return $guard;
	}
	$elements = json_decode( $p['raw'], true );
	if ( ! is_array( $elements ) ) {
		return new WP_Error( 'qrm_el_bad_backup', 'The backup is not valid Elementor data.', array( 'status' => 400 ) );
	}
	return qrm_el_save( $post_id, $guard[0], $elements );
}

add_action(
	'rest_api_init',
	function () {
		$route = '/elementor/(?P<type>pages|posts)/(?P<id>\d+)';
		register_rest_route(
			QRM_SEO_NS,
			$route,
			array(
				'methods'             => 'GET',
				'permission_callback' => 'qrm_seo_can_edit',
				'callback'            => function ( WP_REST_Request $request ) {
					return qrm_el_read( (int) $request['id'], ! empty( $request['raw'] ) );
				},
			)
		);
		register_rest_route(
			QRM_SEO_NS,
			$route . '/patch',
			array(
				'methods'             => 'POST',
				'permission_callback' => 'qrm_seo_can_edit',
				'callback'            => function ( WP_REST_Request $request ) {
					$params = $request->get_json_params();
					return is_array( $params ) ? qrm_el_patch( (int) $request['id'], $params )
						: new WP_Error( 'qrm_el_bad_body', 'Send a JSON object.', array( 'status' => 400 ) );
				},
			)
		);
		register_rest_route(
			QRM_SEO_NS,
			$route . '/restore',
			array(
				'methods'             => 'POST',
				'permission_callback' => 'qrm_seo_can_edit',
				'callback'            => function ( WP_REST_Request $request ) {
					$params = $request->get_json_params();
					return is_array( $params ) ? qrm_el_restore( (int) $request['id'], $params )
						: new WP_Error( 'qrm_el_bad_body', 'Send a JSON object.', array( 'status' => 400 ) );
				},
			)
		);
	}
);
